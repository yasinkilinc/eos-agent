import type { EngineInterface, Register, SessionCompactInput, SessionCompactResult } from 'claude-code'

/** Messages sent and main-session turns started so far: a changed count means the session went on. */
let moves = 0
/** The turn the latest message sent during a turn was typed over or delivered into. */
let sentDuring: string | undefined
/** The instructions of the running /compact whose result is EOS's card; undefined when none is. */
let own: string | undefined

/** Runs `eos-hook <name>` for this session with `fields` in its event: what it printed, '' when it failed. */
async function runHook($: EngineInterface, name: string, fields: Record<string, string> = {}): Promise<string> {
  const env = await $.process.hookEnv()
  const event = { session_id: await $.session.id(), cwd: await $.session.cwd(), ...fields }
  const ran = await $.process.run([env['CLAUDE_PLUGIN_ROOT'] + '/hooks/eos-hook', name], {
    env,
    stdin: JSON.stringify(event),
    timeoutMs: 10000,
  })
  return ran.exitCode === 0 ? ran.stdout : ''
}

/**
 * Runs /compact when the Stop hook of the turn that just ended recorded a
 * request for it (`core.hooks._compact_due`). Asking uses the request up, so a
 * session that already went on is checked before asking and again before running.
 * An old engine, a missing script or a project without .eos means no compaction.
 */
async function compactIfDue($: EngineInterface, seen: number): Promise<void> {
  try {
    if (seen !== moves) return
    // An older engine ignores `accepts`; without it a newer one asks for no card.
    const answer = await runHook($, 'compact-due', { accepts: 'card' })
    if (!answer.trim()) return
    const due = JSON.parse(answer)
    const instructions: unknown = due?.instructions
    if (typeof instructions !== 'string' || seen !== moves) return
    if (due.result === 'card') own = instructions
    try {
      // Settles once the compaction is over.
      await $.command.run({ command: 'compact', args: instructions })
    } finally {
      own = undefined
    }
  } catch {
    // Nobody asked for this compaction: a failure must not show in the session.
  }
}

/**
 * EOS's card in the place of what the harness made of EOS's own compaction
 * (`core.hooks._compact_card`). No card, or a failure, keeps the harness's result.
 * The last answer comes from `compacted`, the transcript before the compaction:
 * the result often holds the summary alone.
 */
async function cardInstead(
  $: EngineInterface,
  compacted: SessionCompactInput['messages'],
  result: SessionCompactResult,
): Promise<SessionCompactResult> {
  try {
    const summary = result.messages?.[0]
    if (!summary?.text.trim()) return result
    const answer = compacted.findLast(message => message.role === 'assistant' && message.text.trim())
    const printed = await runHook($, 'compact-card', {
      compact_summary: summary.text,
      last_assistant_message: answer?.text ?? '',
    })
    if (!printed.startsWith('EOS compaction card.')) return result
    return { messages: [{ role: 'user', text: printed.replace(/\n$/, ''), toolUses: [] }] }
  } catch {
    return result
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
  on('session.compact', async ($, e, next) => {
    // A /compact the user types meanwhile is `manual` too: its instructions tell it apart.
    const isOwn =
      own !== undefined && e.agentId === undefined && e.trigger === 'manual' && e.instructions === own
    if (isOwn) own = undefined
    const result = await next(e)
    return isOwn ? cardInstead($, e.messages, result) : result
  })
}
