# ADR-039: A note is about the lines it cites

## Status

Accepted, 2026-12-22 (2.12.0).

## Context

A note recorded one hash per scoped file, so any edit of the file marked every
note about it. On a host with long wrapper scripts, 161 hand-written notes were
stale; each clean-up was undone by the next edits. In 120 of them every line
holding a name the note cites was still in the file, and all 14 read by hand
still held. A mark that is wrong three times out of four is not read.

## Decision

- Writing a note records `scope_cites` beside `scope_hashes`: per scoped file, a
  6-character hash of each line holding a name the note cites. A name is a
  backticked span, a `--flag` or a code-like word; one on more than 8 lines is
  vocabulary of the file and is left out. At most 40 lines are recorded.
- A changed file marks the note only when one of those lines is gone. A line that
  moved, and a new line naming the same thing, do not.
- A note that cites nothing in the file keeps the whole-file rule, and so does a
  record made by a rule this version does not know (the `v1-` prefix).
- The text `--reaffirm` appends is not a source of citations: it says what changed
  in the file, not what the note claims.
- `eos note record-cites` adds the record to older notes, from the version their
  hash names (the file, or git). A note already wrong about a cited line stays stale.

## Consequences

- A change of behaviour that leaves every cited line as it was is not seen. The
  whole-file hash caught it, among three false marks for each true one.
- A line number a note gives (`run.sh:120`) is not checked: 35 of 42 had moved
  while the claim still held. Cite the name, not the number.
- A note written with the names it is about is monitored more precisely than one
  in prose; the second still goes stale on any edit.
