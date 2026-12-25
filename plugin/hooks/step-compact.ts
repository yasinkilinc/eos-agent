import type { EngineInterface, Register } from 'claude-code'

/** Messages sent and main-session turns started so far: a changed count means the session went on. */
let moves = 0
/** The turn the latest message sent during a turn was typed over or delivered into. */
let sentDuring: string | undefined

/**
 * Runs /compact when the Stop hook of the turn that just ended recorded a
 * request for it (`core.hooks._compact_due`). Asking uses the request up, so a
 * session that already went on is checked before asking and again before running.
 * An old engine, a missing script or a project without .eos means no compaction.
 */
async function compactIfDue($: EngineInterface, seen: number): Promise<void> {
  try {
    if (seen !== moves) return
    const env = await $.process.hookEnv()
    const event = { session_id: await $.session.id(), cwd: await $.session.cwd() }
    const asked = await $.process.run([env['CLAUDE_PLUGIN_ROOT'] + '/hooks/eos-hook', 'compact-due'], {
      env,
      stdin: JSON.stringify(event),
      timeoutMs: 10000,
    })
    if (asked.exitCode !== 0 || !asked.stdout.trim()) return
    const instructions: unknown = JSON.parse(asked.stdout)?.instructions
    if (typeof instructions !== 'string' || seen !== moves) return
    await $.command.run({ command: 'compact', args: instructions })
  } catch {
    // Nobody asked for this compaction: a failure must not show in the session.
  }
}

export const register: Register = on => {
  // A message counts before its turn starts: the UserPromptSubmit hooks run in between.
  on('prompt.submit', ($, e, next) => {
    moves += 1
    // Typed while a turn runs, it is submitted at Enter: before that turn ends, so `seen` counts it.
    if (e.turnId !== undefined) sentDuring = e.turnId
    return next(e)
  })
  on('turn.start', ($, e, next) => {
    if (e.agentId === undefined) moves += 1
    return next(e)
  })
  on('turn.complete', async ($, e, next) => {
    const seen = moves
    const result = await next(e)
    if (e.agentId === undefined && e.reason === 'answer' && e.turnId !== sentDuring) {
      // Not from inside this hook: /compact runs only once the turn has ended.
      $.clock.after(300, () => compactIfDue($, seen))
    }
    return result
  })
}
