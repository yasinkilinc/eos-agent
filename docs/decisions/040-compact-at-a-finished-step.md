# ADR-040: Compact at a finished step

## Status

Accepted, 2026-12-24 (2.13.0). Amends ADR-027; tried on Claude Code 2.1.357
and 2.1.358. Since 2.14.0 EOS can build the result itself (ADR-041).

## Context

A session's context is re-read by every call (ADR-027), and the harness compacts
only when its window is full, mostly in the middle of a task. A compaction asked
for right after a step (a commit, a push, a closed run) summarises finished work
and lowers what every later call re-reads.

Simulation over 141 sessions, 14 days and about 30,100 calls of one working
workspace; cost weights cache read 0.1, 1-hour cache write 2, output 5:

| Policy | Cost | Summaries | Mid-task |
|---|---|---:|---:|
| The harness compacts at its window (baseline) | 0 | 190 | 164 |
| A finished step past 100k, any turn end past 150k (chosen) | -18.6% | 581 | 4 |
| Window lowered to 150k | -20.6% | 515 | 457 |
| Old tool results removed without a summary | +4.4% to +7.7% | 107-119 | 97-113 |

The table assumes a 20k summary and 10k tokens re-read after a compaction.
Measured afterwards on 218 real compactions of the same period: the first call
after one holds a median of 62,000 tokens (largest 99,000), the tenth 87,000, so
the overhead is larger than assumed. With 20k re-read the chosen policy saves
14.7%, with 30k 10.2%; with 50k re-read and a 30k summary it costs 10.1% more.

Lowering the window saves a little more and puts 457 of its 515 summaries in the
middle of a task. Removing old tool results without a summary was dropped:
everything after the removed part is written to the cache again, which costs more
than the reads it saves.

## Decision

The `stop` hook decides, a plugin module (`plugin/hooks/step-compact.ts`) only
applies.

- `[hooks] step_compact_tokens`: a turn that finished a step and holds more
  context than this asks for a compaction. A step is a Bash command that
  succeeded, was not run in the background and is a `git commit`, a `git push`,
  an `eos run finish` or a match of `step_compact_commands`.
- `[hooks] step_compact_max_tokens`: any turn that ends past this size asks,
  step or not.
- Both are 0 (off) by default.
- Nothing is asked when the answer's last paragraph holds a question, background
  work is running (past the hard limit a `monitor` task does not count), the session is in plan mode or unattended
  (`CLAUDE_CODE_SESSION_ATTENDED=0`), or in a subagent or on Devin. After a
  request that no compaction followed, the next one waits for a compaction or
  30,000 more tokens.
- A stop that the `stop` hook blocks asks for nothing. The turn goes on, and its
  next stop is judged as usual and may ask.
- The module takes the request (`eos hook compact-due`, handed out once) after a
  turn that ended with an answer, and runs `/compact` with one line of
  instructions. It gives up when a message was sent during that turn, or a
  message was sent or a turn started since.

What the trial on the harness showed:

- `$.session.compact()` is refused in the mode editor extensions use: "not
  available in a headless (-p / SDK) session yet".
- `$.command.run({ command: 'compact', args })` works there and in a terminal.
  It cannot run inside the `turn.complete` hook, so the module starts it 300 ms
  later.
- The `PreCompact` hook text reaches the summary on that path too. A message
  sent during the compaction is queued and answered after it.
- One-shot runs (`claude -p`) carry `CLAUDE_CODE_SESSION_ATTENDED=0` and never
  compact.

A refusal past a limit is recorded in the session state as one word,
`refused`, beside `compact_due` and `compact_taken`. The entry types come from
a Stop payload of Claude Code 2.1.358: `monitor`, `shell`.

## Consequences

- EOS now edits the context in one case: it replaces the conversation with the
  harness's own summary, and the prompt cache is written again. ADR-027's
  "Nothing here edits the context" holds everywhere else.
- A limit below the context a session holds right after a compaction would
  compact at every turn it applies to. In the measured workspace that context is
  about 60,000 tokens, up to 100,000; set the limits well above it.
- The saving depends on how much a session re-reads afterwards and can turn into
  a cost, so the setting ships off and a project that turns it on should measure
  itself.
- It needs the plugin on Claude Code 2.1.326 or newer with hooks modules turned
  on. On an older one, and in a project without `.eos`, nothing is compacted.
  Tried with `claude plugin test` on published versions: 2.1.281 answers "hooks
  modules are not turned on in this build yet"; from 2.1.292 to 2.1.325 the
  module does not load (`process.hookEnv` is not an event there); 2.1.326, 327,
  328, 335, 345 and 352 pass.
