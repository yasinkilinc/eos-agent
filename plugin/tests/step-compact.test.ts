import type { Args, On } from 'claude-code'
import { describe, expect, mock, test, tier } from 'claude-code/testing'

tier('user')

const ROOT = '/plugins/eos'
const ENV = { CLAUDE_PLUGIN_ROOT: ROOT, CLAUDE_PLUGIN_DATA: '/data/eos' }
const DUE = JSON.stringify({ instructions: 'A step is done.' })
const TURN = { answer: 'Done.', durationMs: 5, isAborted: false, turnId: 't1', reason: 'answer' } as const
const MESSAGE = { text: 'next', wait: false, origin: { kind: 'composer' } } as const

type Reply = { exitCode?: number; stdout?: string; error?: string }

/** Stands for the engine beneath the plugin; the plugin's child process answers `reply`. */
function engine(
  on: On,
  reply: Reply,
  whileAsking: () => Promise<unknown> = async () => {},
  whileEnding: () => Promise<unknown> = async () => {},
) {
  const clock = mock.clock(on)
  const asked: Args<'process.run'>[] = []
  const commands: { command: string; args: string }[] = []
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
    asked.push(e)
    await whileAsking()
    if (reply.error) throw new Error(reply.error)
    const { exitCode = 0, stdout = '' } = reply
    return { value: { exitCode, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('command.run', ($, e) => {
    commands.push({ command: e.command, args: e.args })
    return { text: '' }
  })
  return { clock, asked, commands }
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
    expect(JSON.parse(String(asked[0]?.init?.stdin))).toEqual({ session_id: 'session-1', cwd: '/work/project' })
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
})
