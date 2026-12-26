# ADR-042: The index holds what a constant is worth, and the report counts refusals

## Status

Accepted, 2026-12-26 (2.15.0).

## Context

Two things a session kept paying for were in files EOS already read.

- **Constants.** In a benchmark of 2026-12-17, one of three EOS runs answered "which
  characteristics does it read" with a constant's name and not its value. `eos trace` reached
  the file that declares it, and the index held no constant: on that service 1,740 string
  constants name the short codes the rest of the system uses.
- **Refusals.** ACTION CAPTURE recognised a call a hook or a permission refused, in order to
  leave it out of its share. The same rule refused sessions hundreds of times and no report
  said so.

## Decision

- A parser yields `constants` (name, value as written, owner, line) and `constant_uses`
  beside its symbols. They are not symbols: a file's first eight symbols label its graph node,
  and a constants file would push its class out.
- The value is the source text on one line, cut at 200 characters. `"3"` and `3` stay apart,
  and an alias shows what it points to; EOS does not follow it.
- A name is matched only to a declaration the file can see: the owner before the dot, its own,
  then one of its direct dependencies. A name none of these declares is left out rather than
  guessed.
- `eos trace` prints the values for the file and its direct dependencies, 25 at most. The
  whole reach would list most of a constants file.
- A value that together with its name reads like a credential (the note store's check) is
  stored as NULL and printed as withheld.
- A refusal is grouped by tool and by the first sentence of the refuser's own text, without
  paths, quotes and numbers. From the refused call only the file names are kept, never the
  command (ADR-019). Nothing is written.
- What to do about a refusal is a judgement, so it is a skill the user starts
  (`/eos:retro`), not a hook, and it costs an unrelated session nothing.

## Consequences

- The parse cache and the index have new formats: one full scan after the update.
- Enum constants and Java arrays written with braces are not indexed. The array was not read
  as a field before either.
- The credential check reads names too: a header name under `ACCESS_TOKEN_HEADER` is withheld.
- A session that never calls `eos` gains nothing from the constants. In the benchmark above no
  EOS run called it for that question.
