# ADR-041: EOS builds the result of its own compaction

## Status

Accepted, 2026-12-25 (2.14.0). Extends ADR-040. The trial below ran on Claude
Code 2.1.358 with a throwaway plugin.

## Context

Every call after a compaction re-reads what the compaction left. The harness
leaves a summary and the last answer, and loads the texts of the skills used so
far and the files read last again. Measured in the measured workspace of ADR-040,
14 days, 186 sessions and 231 compactions:

| Measured | Value |
|---|---|
| First call of a new session, median | 33,083 tokens |
| First call after a compaction, median | 62,908 tokens |
| Skill texts put back after a compaction, median | 48,646 characters, 6 skills |
| The summary itself, median | 14,312 characters |
| What the user typed in the session up to the compaction | median 1,028 characters, 90th percentile 7,470 |

Step compaction (ADR-040) compacts about three times as often: 607 times instead
of 200 in the simulation. How much is saved therefore depends on what each
compaction leaves. The simulation with the limits of ADR-040 (100k after a finished
step, 150k at any turn end), against the harness compacting at its window:

| Left on top of a new session's context | Cost |
|---|---:|
| 50k tokens | -4.9% |
| 30k tokens (about what was measured) | -18.9% |
| 20k tokens | -24.3% |
| 10k tokens | -29.3% |
| 5k tokens | -31.6% |

A plugin's `session.compact` hook can return a result of its own. Three ways were
tried with one skill of 5,052 characters and a small model (haiku), in the mode
editor extensions use:

| | The harness's result | The hook returns its own message | Mixed: the summariser runs, the hook puts its summary into its own message |
|---|---|---|---|
| Time | 4,848 ms | 29 and 37 ms | 5,371 ms |
| Context of the next call (34,656 tokens before) | 35,469 | 32,151 and 32,301 | 32,675 |
| Skill text put back | yes | no | no |
| `PreCompact` ran | yes | no | yes |
| `compact_summary` in `PostCompact` | the summary | empty | the summary (3,054 characters) |
| `SessionStart` (compact) text reached the model | yes | yes | no |

After the hook had replaced the result, the `Skill` tool could load the same skill
again.

## Decision

With `[hooks] compact_card = true`, a compaction that EOS started itself results
in one `user` message, the card. The mixed way was chosen: like the second it
leaves the skill texts out, and it keeps the state only the model knows. Without
the summariser, whatever the model learned from tool output and did not write in
an answer is lost; the only further gain is the summariser call.

The card (`core/compact_card.py`), in this order, empty sections left out:

1. One line: this is a compaction result, and the path of the full transcript.
2. What the user typed, word for word, oldest first. A message over 2,000
   characters keeps its first 1,500. Past 8,000 characters in total the oldest
   messages leave, and the card says how many.
3. The open run, the work items the session holds and the last 12 files it changed.
4. The names of the skills the session loaded, by the `Skill` tool or by a slash
   command, with the advice to load one again when its work comes up.
5. The summary, as the harness returns it, without the closing paragraph it adds
   when it kept messages (`The messages after this summary are …`): none follow a
   card.
6. The last answer, word for word; past 4,000 characters its end stays.

A message typed while a turn runs is in the transcript only as a `queued_command`
attachment, and counts as typed. A slash command counts when something was typed
after its name, as `/<name> <arguments>`; `/compact` never does, because what follows
it can be EOS's own text. A peer agent's message, a task notification, the output of a
command, the row of an interrupted request, an `<ide_…>` block and an earlier card do
not count.

A command row that starts with `<command-message>` is taken for a skill or a custom
command and named in item 4; the built-in commands seen start with `<command-name>`.
Both were seen live: a project skill and a custom command each started by the user with
text after it, and `/rename` with a name.

How it runs:

- The `stop` hook decides as in ADR-040. `eos hook compact-due` adds
  `"result": "card"` when the module sent `"accepts": "card"`, the setting is on and
  the transcript can be read. The program and the plugin are updated separately: an
  older module sends no such field and gets the compaction of ADR-040, and an older
  program ignores the field.
- `PreCompact` tells the summariser what EOS adds, so the summary does not repeat
  it, and asks for the step in flight, the user's decisions, open questions,
  conclusions with their `path:line`, failed tries and what is pending. With `[hooks] compact = false` it tells nothing, and
  the summary can repeat what the card holds.
- The module's `session.compact` hook lets the harness compact, hands the summary
  and the last answer to `eos hook compact-card`, and returns what that prints. The
  last answer is the last assistant message with text in the transcript being
  compacted; the harness's result often holds the summary alone. An error, an empty
  or different output, or more than 10 seconds leaves the harness's result.
- EOS's own compaction is recognised by its instructions text:
  `custom_instructions` in the `PreCompact` payload, `e.instructions` in the
  module. A `/compact` the user types has no such text. That one, and the harness
  compacting at its window, keep the harness's result and the `PreCompact` text
  they had.

The setting is off by default and has no effect without step compaction.
`compact_card = false` turns it back.

## Live check

Claude Code 2.1.358, haiku, a small project, on commit ac3b87d. With the card the skill texts stayed
out, and the first message was in the card word for word and quoted by the model.
With the setting off, after a typed `/compact` and with a failing card script the
harness's result stayed. The first call after the compaction held 34,127 tokens
with the card against 36,160 without it when one small skill was loaded, and
33,549 against 33,562 with none. A long real session was not tried.

In that run the last answer was missing from 7 of 10 cards, which was then fixed. The
repeat on 26fd8bd made 9 cards. All 9 replaced the harness's result, held the last
answer, and were without the harness's closing paragraph. With the setting off and after
a typed `/compact` the harness's result stayed again.

The last check, on 794109f, made 8 cards. All 8 replaced the harness's result, held the
last answer and had only "in the card" under "All user messages". The text typed after a
skill's or a custom command's name was in each card once, and the name was in item 4.
Not tried: a skill started without text, one started while a turn was running, and one
called by its plugin's name.

The summary still repeated the user's messages, because the harness's own prompt asks
for a section "All user messages" by name. With the text of 26fd8bd haiku repeated the
list in 15 of 15 cards and opus in 0 of 12; with the present text, which names that
section, it was 0 of 12 on both. Quotes elsewhere in the summary remain (5 of 12 and
4 of 12).

## Consequences

- The skill texts and the files read last do not come back. The model loads or
  reads again what it needs.
- The `SessionStart` (compact) text of any hook does not reach the model, another
  plugin's included. The card carries EOS's own lines on the run, the work items
  and the files, but not the session brief. When EOS hands out a card it forgets
  what that brief recorded as delivered, so the next prompt's brief is whole.
- While a card is awaited, that session start hands out nothing that is given only
  once: a report (`eos report`) waits for the next prompt, a message from another
  session (`eos msg`) for the next hook that can carry it. The same holds when the
  card then fails.
- When the card fails after the summariser was told what EOS adds, the harness's
  result stays, and that summary does not hold the user's messages word for word.
  It says "in the card" without a card. The transcript has them.
- What the limits of 2,000 and 8,000 characters cut from the user's messages is only
  in the transcript, because the summary leaves them out.
- The card reads the whole transcript once. On a loaded machine 600 MB took 2.0 to
  6.5 s, and 2.2 GB took 11.6 to 12.0 s, which is past the 10 second limit; the
  harness's result stays then.
- If a later version of the harness drops the instructions text from the module's
  event, no card is made. If it drops it from the `PreCompact` payload, the
  summariser gets the usual text and the card can hold the same thing twice.
- The session's hook state records the size of each card and of its summary
  (`card`, `card_summary`), so a project can measure what it leaves.
- Not tried: returning a row with tool calls, keeping old rows by their `handle`,
  a session in a terminal, and a long real session.
