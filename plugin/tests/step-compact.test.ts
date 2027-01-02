import type { Args, On, SessionCompactResult, SessionMessage } from 'claude-code'
import { describe, expect, mock, test, tier } from 'claude-code/testing'

tier('user')

const ROOT = '/plugins/eos'
const ENV = { CLAUDE_PLUGIN_ROOT: ROOT, CLAUDE_PLUGIN_DATA: '/data/eos' }
const DUE = JSON.stringify({ instructions: 'A step is done.' })
const DUE_CARD = JSON.stringify({ instructions: 'A step is done.', result: 'card' })
const CARD = 'EOS compaction card.\n\nSummary:\nThe summary.'
const TURN = { answer: 'Done.', durationMs: 5, isAborted: false, turnId: 't1', reason: 'answer' } as const
const MESSAGE = { text: 'next', wait: false, origin: { kind: 'composer' } } as const
/** The compaction the module's own /compact starts. */
const OWN: Args<'session.compact'> = {
  trigger: 'manual',
  instructions: 'A step is done.',
  messages: [{ role: 'user', text: 'go', toolUses: [] }],
}
/** What the harness makes of it: its summary, an empty assistant row, the last answer. */
const HARNESS: SessionCompactResult = {
  messages: [
    { role: 'user', text: 'The summary.', toolUses: [] },
    { role: 'assistant', text: '', toolUses: [] },
    { role: 'assistant', text: 'Done.', toolUses: [] },
  ],
  tokensBefore: 90000,
  tokensAfter: 9000,
}
const REPLACED: SessionCompactResult = { messages: [{ role: 'user', text: CARD, toolUses: [] }] }

const COLD = JSON.stringify({ instructions: 'Continue from the note.', prompt: 'Write the note.' })
const HOUR = 3_600_000
const SDK = { text: 'carry on', wait: false, origin: { kind: 'sdk' } } as const

type Reply = { exitCode?: number; stdout?: string; error?: string }
type Compacting = {
  /** What `eos-hook compact-card` answers. */
  card?: Reply
  /** What the harness's own compaction results in; an Error is thrown. */
  harness?: SessionCompactResult | Error
  /** Runs while the module's /compact runs. */
  whileCompacting?: () => Promise<unknown>
}

/** Stands for the engine beneath the plugin; `eos-hook compact-due` answers `reply`. */
function engine(
  on: On,
  reply: Reply,
  whileAsking: () => Promise<unknown> = async () => {},
  whileEnding: () => Promise<unknown> = async () => {},
  { card = {}, harness = HARNESS, whileCompacting = async () => {} }: Compacting = {},
) {
  const clock = mock.clock(on)
  const asked: Args<'process.run'>[] = []
  const cards: Args<'process.run'>[] = []
  const commands: { command: string; args: string }[] = []
  const compactions: Args<'session.compact'>[] = []
  on('prompt.submit', ($, e) => ({ text: e.text }))
  on('turn.start', ($, e) => ({ turnId: e.turnId }))
  on('turn.complete', async ($, e) => {
    await whileEnding()
    return { text: e.answer }
  })
  on('session.id', () => ({ value: 'session-1' }))
  on('session.cwd', () => ({ value: '/work/project' }))
  on('process.hookEnv', () => ({ value: ENV }))
  on('process.run', async ($, e) => {
    const isCard = e.argv[1] === 'compact-card'
    if (isCard) {
      cards.push(e)
    } else {
      asked.push(e)
      await whileAsking()
    }
    const { exitCode = 0, stdout = '', error } = isCard ? card : reply
    if (error) throw new Error(error)
    return { value: { exitCode, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('command.run', async ($, e) => {
    commands.push({ command: e.command, args: e.args })
    await whileCompacting()
    return { text: '' }
  })
  on('session.compact', ($, e) => {
    compactions.push(e)
    if (harness instanceof Error) throw harness
    return harness
  })
  return { clock, asked, cards, commands, compactions }
}

describe('step-compact', () => {
  test('a due answer runs /compact once with its instructions', async ($, on) => {
    const { clock, asked, commands } = engine(on, { stdout: DUE + '\n' })
    await $.turn.start({ text: 'go', turnId: 't1' })
    const result = await $.turn.complete(TURN)
    expect(result.text).toBe('Done.')
    expect(asked.length).toBe(0)
    await clock.advance(5000)
    expect(asked.length).toBe(1)
    expect(asked[0]?.argv).toEqual([ROOT + '/hooks/eos-hook', 'compact-due'])
    expect(asked[0]?.init?.env).toEqual(ENV)
    expect(asked[0]?.init?.timeoutMs).toBe(10000)
    // An older engine ignores `accepts` and answers without a `result`, as here.
    expect(JSON.parse(String(asked[0]?.init?.stdin))).toEqual({
      session_id: 'session-1',
      cwd: '/work/project',
      accepts: 'card',
    })
    expect(commands).toEqual([{ command: 'compact', args: 'A step is done.' }])
  })

  test('an empty answer runs nothing', async ($, on) => {
    const { clock, asked, commands } = engine(on, {})
    await $.turn.complete(TURN)
    await clock.advance(5000)
    expect(asked.length).toBe(1)
    expect(commands).toEqual([])
  })

  test("a subagent's turn asks nothing", async ($, on) => {
    const { clock, asked, commands } = engine(on, { stdout: DUE })
    await $.turn.complete({ ...TURN, agentId: 'a1' })
    await clock.advance(5000)
    expect(asked.length).toBe(0)
    expect(commands).toEqual([])
  })

  test("a subagent's turn does not cancel the main session's compaction", async ($, on) => {
    const { clock, commands } = engine(on, { stdout: DUE })
    await $.turn.complete(TURN)
    await $.turn.start({ text: 'sub', turnId: 's1', agentId: 'a1' })
    await clock.advance(5000)
    expect(commands.length).toBe(1)
  })

  for (const [name, ended] of [
    ['an aborted', { isAborted: true, reason: 'aborted' }],
    ['a refused', { reason: 'refusal', refusal: { category: null, explanation: null } }],
    ['a failed', { reason: 'error' }],
  ] as const) {
    test(`${name} turn asks nothing`, async ($, on) => {
      const { clock, asked, commands } = engine(on, { stdout: DUE })
      await $.turn.complete({ ...TURN, ...ended })
      await clock.advance(5000)
      expect(asked.length).toBe(0)
      expect(commands).toEqual([])
    })
  }

  test('a turn started before the question leaves the request untaken', async ($, on) => {
    const { clock, asked, commands } = engine(on, { stdout: DUE })
    await $.turn.complete(TURN)
    await $.turn.start({ text: 'next', turnId: 't2' })
    await clock.advance(5000)
    expect(asked.length).toBe(0)
    expect(commands).toEqual([])
  })

  test('a turn started before the command runs cancels it', async ($, on) => {
    const { clock, asked, commands } = engine(on, { stdout: DUE }, () => $.turn.start({ text: 'next', turnId: 't2' }))
    await $.turn.complete(TURN)
    await clock.advance(5000)
    expect(asked.length).toBe(1)
    expect(commands).toEqual([])
  })

  test('a message sent before the question leaves the request untaken', async ($, on) => {
    const { clock, asked, commands } = engine(on, { stdout: DUE })
    await $.turn.complete(TURN)
    await $.prompt.submit(MESSAGE)
    await clock.advance(5000)
    expect(asked.length).toBe(0)
    expect(commands).toEqual([])
  })

  test('a message typed over the turn that is ending leaves the request untaken', async ($, on) => {
    const { clock, asked, commands } = engine(on, { stdout: DUE })
    await $.turn.start({ text: 'go', turnId: 't1' })
    await $.prompt.submit({ ...MESSAGE, turnId: 't1' })
    await $.turn.complete(TURN)
    await clock.advance(5000)
    expect(asked.length).toBe(0)
    expect(commands).toEqual([])
  })

  // Sent to an idle session a prompt carries no turn id; typed over a turn, that earlier turn's.
  for (const [name, own] of [
    ['sent to an idle session', MESSAGE],
    ['typed over the turn before', { ...MESSAGE, turnId: 't0' }],
  ] as const) {
    test(`a turn's own message does not cancel its compaction: ${name}`, async ($, on) => {
      const { clock, commands } = engine(on, { stdout: DUE })
      await $.prompt.submit(own)
      await $.turn.start({ text: 'next', turnId: 't1' })
      await $.turn.complete(TURN)
      await clock.advance(5000)
      expect(commands.length).toBe(1)
    })
  }

  test("a message sent while another plugin still handles the turn's end counts", async ($, on) => {
    const { clock, asked } = engine(on, { stdout: DUE }, undefined, () => $.prompt.submit(MESSAGE))
    await $.turn.complete(TURN)
    await clock.advance(5000)
    expect(asked.length).toBe(0)
  })

  test('a message sent before the command runs cancels it, its turn not started yet', async ($, on) => {
    const { clock, asked, commands } = engine(on, { stdout: DUE }, () => $.prompt.submit(MESSAGE))
    await $.turn.complete(TURN)
    await clock.advance(5000)
    expect(asked.length).toBe(1)
    expect(commands).toEqual([])
  })

  for (const [name, reply] of [
    ['an error', { error: 'ENOENT' }],
    ['a non-zero exit', { exitCode: 2, stdout: DUE }],
    ['text that is not JSON', { stdout: 'usage: eos' }],
    ['JSON without instructions', { stdout: 'null' }],
  ] as const) {
    test(`a failing eos-hook leaves the answer unchanged: ${name}`, async ($, on) => {
      const { clock, asked, commands } = engine(on, reply)
      const result = await $.turn.complete(TURN)
      expect(result.text).toBe('Done.')
      await clock.advance(5000)
      expect(asked.length).toBe(1)
      expect(commands).toEqual([])
    })
  }

  test('a card answer replaces the compaction result with one user row', async ($, on) => {
    const results: SessionCompactResult[] = []
    const { clock, commands, compactions } = engine(on, { stdout: DUE_CARD }, undefined, undefined, {
      card: { stdout: CARD + '\n' },
      whileCompacting: async () => results.push(await $.session.compact(OWN)),
    })
    await $.turn.complete(TURN)
    await clock.advance(5000)
    expect(commands).toEqual([{ command: 'compact', args: 'A step is done.' }])
    expect(results).toEqual([REPLACED])
    expect(compactions.length).toBe(1)
  })

  // The result's rows count for the summary only: the harness often keeps no message after it.
  const SUMMARY: SessionMessage = { role: 'user', text: 'The summary.', toolUses: [] }
  const ASKED: SessionMessage = { role: 'user', text: 'go', toolUses: [] }
  const EARLIER: SessionMessage = { role: 'assistant', text: 'An earlier answer.', toolUses: [] }
  const ANSWER: SessionMessage = { role: 'assistant', text: 'The last answer.', toolUses: [] }
  const EMPTY: SessionMessage = { role: 'assistant', text: ' ', toolUses: [] }
  const TOOL_CALL: SessionMessage = { role: 'assistant', text: '', toolUses: [{ tool_use_id: 'u1', tool: 'Bash', input: {} }] }
  const TOOL_RESULT: SessionMessage = { role: 'user', text: 'tool output', toolUses: [] }
  for (const [name, messages, kept, answer] of [
    ['the result holds only the summary', [ASKED, EARLIER, ASKED, ANSWER], [], 'The last answer.'],
    ['the harness kept another message', [ASKED, ANSWER], [EARLIER], 'The last answer.'],
    ['an empty row follows the answer', [ASKED, ANSWER, EMPTY], [], 'The last answer.'],
    ['tool rows follow the answer', [ASKED, ANSWER, TOOL_CALL, TOOL_RESULT], [], 'The last answer.'],
    ['nothing was answered', [ASKED, TOOL_CALL, TOOL_RESULT], [EARLIER], ''],
  ] as [string, SessionMessage[], SessionMessage[], string][]) {
    test(`the card script gets the summary and the last answer: ${name}`, async ($, on) => {
      const { clock, cards } = engine(on, { stdout: DUE_CARD }, undefined, undefined, {
        card: { stdout: CARD },
        harness: { messages: [SUMMARY, ...kept] },
        whileCompacting: () => $.session.compact({ ...OWN, messages }),
      })
      await $.turn.complete(TURN)
      await clock.advance(5000)
      expect(cards.length).toBe(1)
      expect(cards[0]?.argv).toEqual([ROOT + '/hooks/eos-hook', 'compact-card'])
      expect(cards[0]?.init?.env).toEqual(ENV)
      expect(cards[0]?.init?.timeoutMs).toBe(10000)
      expect(JSON.parse(String(cards[0]?.init?.stdin))).toEqual({
        session_id: 'session-1',
        cwd: '/work/project',
        compact_summary: 'The summary.',
        last_assistant_message: answer,
      })
    })
  }

  // Each runs while the module's own /compact does; the card script would answer.
  for (const [name, due, compaction] of [
    ['a due answer without result leaves the compaction result alone', DUE, OWN],
    ['an auto compaction keeps the harness result', DUE_CARD, { ...OWN, trigger: 'auto' }],
    ["a subagent's compaction keeps the harness result", DUE_CARD, { ...OWN, agentId: 'a1' }],
    [
      'a /compact typed with other instructions keeps the harness result',
      DUE_CARD,
      { ...OWN, instructions: 'Keep the plan.' },
    ],
    [
      'a /compact typed without instructions keeps the harness result',
      DUE_CARD,
      { trigger: 'manual', messages: OWN.messages },
    ],
  ] as const) {
    test(name, async ($, on) => {
      const results: SessionCompactResult[] = []
      const { clock, cards, compactions } = engine(on, { stdout: due }, undefined, undefined, {
        card: { stdout: CARD },
        whileCompacting: async () => results.push(await $.session.compact(compaction)),
      })
      await $.turn.complete(TURN)
      await clock.advance(5000)
      expect(results).toEqual([HARNESS])
      expect(cards).toEqual([])
      expect(compactions.length).toBe(1)
    })
  }

  // With no /compact of the module's running.
  for (const [name, compaction] of [
    ['without instructions', { trigger: 'manual', messages: OWN.messages }],
    ["with EOS's own text", OWN],
  ] as const) {
    test(`a typed /compact keeps the harness result: ${name}`, async ($, on) => {
      const { cards } = engine(on, {}, undefined, undefined, { card: { stdout: CARD } })
      expect(await $.session.compact(compaction)).toEqual(HARNESS)
      expect(cards).toEqual([])
    })
  }

  for (const [name, harness] of [
    ['a skipped compaction is passed on', { skip: 'blocked by a hook' }],
    [
      'a compaction without a summary text is passed on',
      { messages: [{ role: 'user', text: ' ', toolUses: [] }, { role: 'assistant', text: 'Done.', toolUses: [] }] },
    ],
  ] as [string, SessionCompactResult][]) {
    test(name, async ($, on) => {
      const results: SessionCompactResult[] = []
      const { clock, cards, compactions } = engine(on, { stdout: DUE_CARD }, undefined, undefined, {
        card: { stdout: CARD },
        harness,
        whileCompacting: async () => results.push(await $.session.compact(OWN)),
      })
      await $.turn.complete(TURN)
      await clock.advance(5000)
      expect(results).toEqual([harness])
      expect(cards).toEqual([])
      expect(compactions.length).toBe(1)
    })
  }

  for (const [name, card] of [
    ['a non-zero exit', { exitCode: 1, stdout: CARD }],
    ['empty output', { stdout: '' }],
    ['other output', { stdout: 'oops' }],
    ['an error', { error: 'ENOENT' }],
  ] as const) {
    test(`a failing card script keeps the harness result: ${name}`, async ($, on) => {
      const results: SessionCompactResult[] = []
      const { clock, cards, compactions } = engine(on, { stdout: DUE_CARD }, undefined, undefined, {
        card,
        whileCompacting: async () => results.push(await $.session.compact(OWN)),
      })
      await $.turn.complete(TURN)
      await clock.advance(5000)
      expect(results).toEqual([HARNESS])
      expect(cards.length).toBe(1)
      expect(compactions.length).toBe(1)
    })
  }

  test("the harness's own failure is passed on", async ($, on) => {
    const failures: string[] = []
    const { clock, cards, compactions } = engine(on, { stdout: DUE_CARD }, undefined, undefined, {
      card: { stdout: CARD },
      harness: new Error('summariser down'),
      whileCompacting: () => $.session.compact(OWN).catch(error => failures.push(String(error))),
    })
    await $.turn.complete(TURN)
    await clock.advance(5000)
    expect(failures.length).toBe(1)
    expect(failures[0]).toContain('session.compact')
    expect(cards).toEqual([])
    expect(compactions.length).toBe(1)
  })

  for (const [name, whileCompacting] of [
    ['the command returned', async () => {}],
    [
      'the command failed',
      async () => {
        throw new Error('refused')
      },
    ],
  ] as const) {
    test(`the mark does not outlive its compaction: ${name}`, async ($, on) => {
      const { clock, cards, commands } = engine(on, { stdout: DUE_CARD }, undefined, undefined, {
        card: { stdout: CARD },
        whileCompacting,
      })
      await $.turn.complete(TURN)
      await clock.advance(5000)
      expect(commands.length).toBe(1)
      expect(await $.session.compact(OWN)).toEqual(HARNESS)
      expect(cards).toEqual([])
    })
  }

  test('the mark is used up by the compaction it was set for', async ($, on) => {
    const results: SessionCompactResult[] = []
    const { clock, cards } = engine(on, { stdout: DUE_CARD }, undefined, undefined, {
      card: { stdout: CARD },
      whileCompacting: async () => {
        results.push(await $.session.compact(OWN))
        results.push(await $.session.compact(OWN))
      },
    })
    await $.turn.complete(TURN)
    await clock.advance(5000)
    expect(results).toEqual([REPLACED, HARNESS])
    expect(cards.length).toBe(1)
  })
})

/** The engine beneath the plugin for a prompt sent to a cold session. */
function coldEngine(
  on: On,
  {
    due = { stdout: COLD } as Reply,
    card = { stdout: CARD } as Reply,
    note = { isAnswered: true, text: 'THE NOTE' } as { isAnswered: boolean; text?: string } | Error,
    compact = async (): Promise<unknown> => {},
  } = {},
) {
  const clock = mock.clock(on)
  const events: string[] = []
  const sent: Args<'prompt.submit'>[] = []
  const asked: unknown[] = []
  const cards: unknown[] = []
  const prompts: string[] = []
  const compactions: unknown[] = []
  on('prompt.submit', ($, e) => {
    events.push('prompt ' + e.text)
    sent.push(e)
    return { text: e.text }
  })
  on('turn.complete', ($, e) => ({ text: e.answer }))
  on('session.id', () => ({ value: 'session-1' }))
  on('session.cwd', () => ({ value: '/work/project' }))
  on('process.hookEnv', () => ({ value: ENV }))
  on('process.run', ($, e) => {
    const isDue = e.argv[1] === 'cold-due'
    if (isDue) asked.push(e.argv)
    if (e.argv[1] === 'compact-card') cards.push(JSON.parse(String(e.init?.stdin)))
    const { exitCode = 0, stdout = '', error } = isDue ? due : e.argv[1] === 'compact-card' ? card : {}
    if (error) throw new Error(error)
    return { value: { exitCode, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('model.complete', ($, e) => {
    prompts.push(String(e.prompt))
    if (note instanceof Error) throw note
    const usage = { input_tokens: 1, output_tokens: 1, cache_read_input_tokens: 0, cache_creation_input_tokens: 0 }
    return {
      value: note.isAnswered
        ? { isAnswered: true, text: note.text ?? '', usage }
        : { isAnswered: false, reason: 'api-error', status: 529, error: 'overloaded', usage },
    } as never
  })
  on('command.run', async ($, e) => {
    events.push(`/${e.command} ${e.args}`)
    await compact()
    return { text: '' }
  })
  on('session.compact', ($, e) => {
    compactions.push(e)
    return HARNESS
  })
  return { clock, events, sent, asked, cards, prompts, compactions }
}

describe('cold note', () => {
  const COLD_OWN: Args<'session.compact'> = {
    trigger: 'manual',
    instructions: 'Continue from the note.',
    messages: [
      { role: 'user', text: 'fix the flow', toolUses: [] },
      {
        role: 'assistant',
        text: 'Looking.',
        toolUses: [{ tool_use_id: 'u1', tool: 'Bash', input: { command: 'git status' } }],
      },
      { role: 'user', text: '', toolUses: [], toolResults: [{ tool_use_id: 'u1', text: 'clean\n' + 'x'.repeat(9000), isError: false }] },
      { role: 'assistant', text: 'It is fixed.', toolUses: [] },
    ] as SessionMessage[],
  }

  test('the first prompt of a cold session is held, and sent after the compaction', async ($, on) => {
    const { clock, events, sent } = coldEngine(on)
    const first = await $.prompt.submit(SDK)
    expect(typeof first.drop).toBe('string')
    expect(events).toEqual([])
    await clock.advance(5000)
    expect(events).toEqual(['/compact Continue from the note.', 'prompt carry on'])
    expect(sent[0]?.origin).toEqual({ kind: 'plugin', name: 'eos', asUser: true })
  })

  test('the notice holds the prompt, which a session closed meanwhile never sends again', async ($, on) => {
    coldEngine(on)
    expect((await $.prompt.submit(SDK)).drop).toContain('carry on')
  })

  test('the compaction results in the card around the note, without the harness', async ($, on) => {
    const results: SessionCompactResult[] = []
    const { clock, cards, prompts, compactions } = coldEngine(on, {
      compact: async () => results.push(await $.session.compact(COLD_OWN)),
    })
    await $.prompt.submit(SDK)
    await clock.advance(5000)
    expect(results).toEqual([REPLACED])
    expect(compactions).toEqual([])
    expect(cards).toEqual([
      { session_id: 'session-1', cwd: '/work/project', compact_summary: 'THE NOTE', last_assistant_message: 'It is fixed.' },
    ])
    expect(prompts.length).toBe(1)
    for (const part of ['fix the flow', 'Looking.', 'git status', 'clean', 'It is fixed.', 'Write the note.']) {
      expect(prompts[0]).toContain(part)
    }
    expect((prompts[0] ?? '').length).toBeLessThan(2000)
  })

  for (const [name, options] of [
    ['the model refused', { note: { isAnswered: false } }],
    ['the model threw', { note: new Error('blocked') }],
    ['the note is empty', { note: { isAnswered: true, text: ' ' } }],
    ['the card script failed', { card: { exitCode: 1 } }],
  ] as const) {
    test(`no note skips the compaction and the prompt still goes: ${name}`, async ($, on) => {
      const results: SessionCompactResult[] = []
      const { clock, sent, compactions } = coldEngine(on, {
        ...options,
        compact: async () => results.push(await $.session.compact(COLD_OWN)),
      })
      await $.prompt.submit(SDK)
      await clock.advance(5000)
      expect(results.length).toBe(1)
      expect(typeof results[0]?.skip).toBe('string')
      expect(compactions).toEqual([])
      expect(sent.map(e => e.text)).toEqual(['carry on'])
    })
  }

  test('a failing /compact still sends the prompt', async ($, on) => {
    const { clock, sent } = coldEngine(on, {
      compact: async () => {
        throw new Error('refused')
      },
    })
    await $.prompt.submit(SDK)
    await clock.advance(5000)
    expect(sent.map(e => e.text)).toEqual(['carry on'])
  })

  test('a prompt sent while the note is written waits its turn', async ($, on) => {
    const { clock, sent, asked } = coldEngine(on, {
      compact: async () => {
        expect(typeof (await $.prompt.submit({ ...SDK, text: 'and this' })).drop).toBe('string')
      },
    })
    await $.prompt.submit(SDK)
    await clock.advance(5000)
    expect(sent.map(e => e.text)).toEqual(['carry on', 'and this'])
    expect(asked.length).toBe(1)
  })

  for (const [name, due] of [
    ['a warm or small session', {}],
    ['an older engine', { exitCode: 2, stdout: 'unknown event' }],
    ['a missing script', { error: 'ENOENT' }],
    ['text that is not JSON', { stdout: 'usage' }],
  ] as const) {
    test(`the prompt goes straight through: ${name}`, async ($, on) => {
      const { clock, events } = coldEngine(on, { due })
      expect((await $.prompt.submit(SDK)).text).toBe('carry on')
      await clock.advance(5000)
      expect(events).toEqual(['prompt carry on'])
    })
  }

  for (const [name, prompt] of [
    ['a notification', { ...SDK, origin: { kind: 'task-notification' } }],
    ['a slash command', { ...SDK, command: 'cost' }],
    ['an image', { ...SDK, attachments: [{ type: 'image', id: 'i1' }] }],
    ['a prompt typed over a turn', { ...SDK, turnId: 't1' }],
  ] as const) {
    test(`never asked for ${name}`, async ($, on) => {
      const { asked, sent } = coldEngine(on)
      await $.prompt.submit(prompt as never)
      expect(asked).toEqual([])
      expect(sent.length).toBe(1)
    })
  }

  test('after a turn of this process it asks only once the hour has passed', async ($, on) => {
    const { clock, asked } = coldEngine(on, { due: {} })
    await $.turn.complete(TURN)
    await clock.advance(HOUR - 1000)
    await $.prompt.submit(SDK)
    expect(asked).toEqual([])
    await clock.advance(2000)
    await $.prompt.submit(SDK)
    expect(asked.length).toBe(1)
  })
})
