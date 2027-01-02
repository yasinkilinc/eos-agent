# ADR-044: Continue from a note when the prompt cache is cold

## Status

Accepted, 2027-01-02 (2.18.0), off by default. Extends ADR-041.

## Context

Claude Code keeps a conversation in the prompt cache for an hour. The first prompt
after that writes the whole conversation again, at twice the input price. Two ways
around it were measured in the workspace of ADR-040, 63 sessions of 8 days, in which
40 returns came after more than an hour. 25 of them had already been compacted. Of
the 15 cold ones, 11 were sessions that had been closed and were opened again.

| | Saved, share of the bill |
|---|---:|
| Keep the cache warm with up to 2 cheap requests | 0.54% at best, -0.08% at worst |
| Continue from a note, sessions over 100k tokens | 1.78% |
| The same, if 30k tokens are then read again | 1.18% |
| The same, if 50k tokens are then read again | 0.83% |

The note rows rest on 6 or 7 returns. A request that keeps the cache warm cannot
reach a closed session, and it also pays for the sessions nobody comes back to.

## Decision

With `[hooks] cold_note_tokens = N` above 0, the first prompt a person sends to a main
session that holds at least N tokens and whose last answer is over an hour old is
held. A small model (haiku) writes a note from the transcript, the conversation is
compacted into the card of ADR-041 with that note as its summary, and the prompt is
sent again. The card still has the user's messages and the last answer word for word.

- The `cold-due` hook decides, from the tail of the transcript whose path
  `session-start` recorded. It says no while the cache is warm, when the last answer
  wrote to the 5 minute cache, and when a compaction came after the last answer.
- The plugin's module asks at the first prompt of a process, and after that only
  when its last turn ended an hour ago.
- The compaction is the module's own `/compact`. Its `session.compact` hook answers
  without the harness's summariser, which would read the conversation at the full
  price.
- The small model reads the messages in full, each tool call and each result as one
  line of at most 300 characters, and the last 300,000 characters in total.
- No note means no compaction. When the model, the card script or `/compact` fails,
  the prompt goes to the conversation as it is.

`/compact` cannot run inside the hook that holds the prompt: Claude Code rejects it
there. That is why the prompt is dropped and sent again.

## Checked

- Claude Code 2.1.358, a throwaway plugin, haiku, a session driven by a program: a
  `session.compact` hook that returned its own message took a session from 43,797
  tokens to 882 in 652 ms, and the next answer used the message.
- `claude plugin test plugin` and `tests/test_hooks_cold_note.py`.
- Two real sessions reopened in an editor extension (2.1.358), 4 and 5 days old. One went
  from 200,009 tokens to a card of 3,641 in 8.3 s, and the prompt sent again was answered
  correctly 26 s after it was held; that first call wrote 24,736 tokens to the cache. The
  other went from 141,297 to 2,652 in 6.9 s, but its process was closed as the note was
  finished, so the prompt was never sent again. Since 2.18.1 the notice holds its text.

## Consequences

- The conversation goes on from a summary. Details the note and the card leave out
  are only in the transcript, whose path the card names.
- The prompt is sent again by the plugin. Claude Code marks it as the plugin's, and
  does not expand its `@file` mentions.
- A prompt with an image or a file is not held, because it could not be sent again. It
  goes to the cold conversation.
- The prompt waits for the small model. A session closed meanwhile does not send it again.
- With the setting on, the first prompt of each process starts one more hook script.
