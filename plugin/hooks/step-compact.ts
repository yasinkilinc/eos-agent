import type { EngineInterface, Register, SessionCompactInput, SessionCompactResult } from 'claude-code'

/** Messages sent and main-session turns started so far: a changed count means the session went on. */
let moves = 0
/** The turn the latest message sent during a turn was typed over or delivered into. */
let sentDuring: string | undefined
/** The instructions of the running /compact whose result is EOS's card; undefined when none is. */
let own: string | undefined

/** The prompt cache's life. The engine decides; this only saves asking it at every prompt. */
const CACHE_MS = 3_600_000
/** What a person sent: the terminal, a phone or web client, an editor extension. */
const PERSON = new Set(['composer', 'bridge', 'sdk'])
/** In characters: about 100,000 tokens of transcript, and one line of a tool call or its result. */
const TRANSCRIPT_LIMIT = 300_000
const TOOL_LIMIT = 300
const HELD =
  'EOS: the prompt cache expired, so a short note is being written from the conversation. Keep the session open: your message is sent again by itself.'
/** When the main session's last turn of this process ended. */
let endedAt: number | undefined
/** The prompts held while a note is written; undefined when none is. */
let held: string[] | undefined
/** The instructions of the /compact whose result is the note, and what the small model is asked. */
let cold: { instructions: string; prompt: string } | undefined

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
    return (await cardAround($, compacted, summary.text)) ?? result
  } catch {
    return result
  }
}

/** The card `eos-hook compact-card` builds around `summary`; undefined when it prints none. */
async function cardAround(
  $: EngineInterface,
  compacted: SessionCompactInput['messages'],
  summary: string,
): Promise<SessionCompactResult | undefined> {
  const answer = compacted.findLast(message => message.role === 'assistant' && message.text.trim())
  const printed = await runHook($, 'compact-card', {
    compact_summary: summary,
    last_assistant_message: answer?.text ?? '',
  })
  if (!printed.startsWith('EOS compaction card.')) return undefined
  return { messages: [{ role: 'user', text: printed.replace(/\n$/, ''), toolUses: [] }] }
}

/** What the small model reads: messages in full, a tool call and its result as one short line each. */
function transcriptOf(messages: SessionCompactInput['messages']): string {
  const short = (text: string) => text.replace(/\s+/g, ' ').trim().slice(0, TOOL_LIMIT)
  const lines = messages.flatMap(message => [
    ...(message.text.trim() ? [`${message.role}: ${message.text.trim()}`] : []),
    ...message.toolUses.map(use => `tool ${use.tool}: ${short(JSON.stringify(use.input))}`),
    ...(message.toolResults ?? []).map(result => `result: ${short(result.text)}`),
  ])
  return lines.join('\n').slice(-TRANSCRIPT_LIMIT)
}

/** Whether the prompt being sent finds the cache expired in a large session (`core.hooks._cold_due`). */
async function isCold($: EngineInterface): Promise<boolean> {
  try {
    if (endedAt !== undefined && (await $.clock.now()) - endedAt < CACHE_MS) return false
    const answer = await runHook($, 'cold-due')
    if (!answer.trim()) return false
    const due = JSON.parse(answer)
    if (typeof due?.instructions !== 'string' || typeof due.prompt !== 'string') return false
    cold = { instructions: due.instructions, prompt: due.prompt }
    return true
  } catch {
    return false
  }
}

/** Compacts into the note, then sends what was held, whether or not there is a note. */
async function continueFromNote($: EngineInterface): Promise<void> {
  try {
    await $.command.run({ command: 'compact', args: cold?.instructions ?? '' })
  } catch {
    // The prompts go to the conversation as it is.
  }
  cold = undefined
  const prompts = held ?? []
  held = undefined
  for (const text of prompts) {
    // Settles once its turn is queued or over: the next one must not wait for that.
    void $.prompt.submit({ text, asUser: true }).catch(() => $.ui.log(`EOS could not send your message again: ${text}`))
  }
}

/**
 * The note in the place of a compaction that would read the whole conversation at
 * the full price. Without a note the compaction is skipped, never run by the harness.
 */
async function noteInstead(
  $: EngineInterface,
  compacted: SessionCompactInput['messages'],
  prompt: string,
): Promise<SessionCompactResult> {
  try {
    const reply = await $.model.complete({
      model: 'haiku',
      effort: 'low',
      maxTokens: 4096,
      timeoutMs: 120_000,
      prompt: `<transcript>\n${transcriptOf(compacted)}\n</transcript>\n\n${prompt}`,
    })
    const card = reply.isAnswered && reply.text.trim() ? await cardAround($, compacted, reply.text) : undefined
    if (card) return card
  } catch {
    // As without an answer.
  }
  return { skip: 'EOS wrote no note; the conversation stays as it is.' }
}

export const register: Register = on => {
  // A message counts before its turn starts: the UserPromptSubmit hooks run in between.
  on('prompt.submit', async ($, e, next) => {
    moves += 1
    // An attachment cannot be sent again, and a message typed over a turn finds the cache warm.
    const isPlain = e.command === undefined && !e.isMeta && e.turnId === undefined && !e.attachments?.length
    if (isPlain && PERSON.has(e.origin.kind)) {
      if (held === undefined && (await isCold($))) {
        held = []
        // Not from inside this hook: /compact runs only once the session is idle.
        $.clock.after(0, () => continueFromNote($))
      }
      if (held !== undefined) {
        held.push(e.text)
        // With the text: a session closed before the note is done never sends it.
        return { drop: `${HELD}\n\n${e.text}` }
      }
    }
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
    if (e.agentId === undefined) endedAt = await $.clock.now()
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
    if (cold && e.agentId === undefined && e.trigger === 'manual' && e.instructions === cold.instructions) {
      return noteInstead($, e.messages, cold.prompt)
    }
    const result = await next(e)
    return isOwn ? cardInstead($, e.messages, result) : result
  })
}
