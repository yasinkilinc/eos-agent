---
name: retro
description: Retrospective on this project's sessions — which refusals and failures repeat, and the one change that ends each.
disable-model-invocation: true
argument-hint: "[session id or topic; empty: the last 20 sessions and this one]"
---

!`eos consolidate "${CLAUDE_PROJECT_DIR:-.}" --refusals 2>/dev/null || echo "No refusal count: eos on PATH is missing or older than 2.15.0."`

You are improving the **environment** sessions work in, so the next one does not
pay for the same thing again. Scope from the user: `$ARGUMENTS`

## 1. Collect

Three sources, all read:

- the refusals counted above;
- `eos run list .` — the failed runs, and `eos run show . <id>` for a lesson that
  two of them share;
- this conversation, or the session the user named: where a fact took many calls
  to find, where a mistake was corrected, where one call returned far more than
  was used.

Done when every item is either on your list with its count, or dropped because it
happened once and cost little.

## 2. Find the cause

For each item, open one or two real occurrences and say what the session was
**after** when it went wrong. A refusal names the rule; the cause is usually what
the session could not find another way. "Reads the wrapper's source to learn its
flags" is a symptom; "its `--help` leaves out the target names" is a cause.

Done when each cause names a file, a command or a missing fact.

## 3. Pick one place for the fix

The first row that fits:

| The cause | The fix |
|---|---|
| A fixed pattern a program can recognise | A check: hook, linter rule, test, CI step |
| A check exists but is unwired, wrong or too wide | Repair that check |
| A tool does not answer the question it is asked | The tool: its `--help`, an option, a shorter output |
| Raw commands are used where a wrapper exists | The wrapper's entry in `capabilities.toml` |
| A recurring task is improvised each time | `eos procedure new`, or a step in the recorded one |
| A fact nobody could look up | `eos note add`, titled with the words a session would type |
| An instruction is missed, stale or repeated | Edit or delete that line |
| It takes judgement every time | One line in the reviewer's standards |

`CLAUDE.md` and `AGENTS.md` are the last resort: every session pays for every line.
Before writing or editing anything an agent reads, read [WRITING.md](WRITING.md).

## 4. Present, then wait

Order by what the item costs: count times calls lost. For each: what repeats (with
its count), the cause, the fix with its file, and what will show that it worked.
Put the items you dropped in one line. Change nothing until the user picks.

## 5. After a fix

Note the time. `eos consolidate . --refusals --since <time>` counts only what came
after it; the item is closed when its line is gone or its count has fallen.
