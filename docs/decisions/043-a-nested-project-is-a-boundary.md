# ADR-043: A project inside a project is a boundary

## Status

Accepted, 2027-01-01 (2.17.0).

## Context

`.eos` already worked per directory: a hook, the watcher and the workspace lookup each pick the
nearest project above a file. The scan did not. It skipped the inner `.eos` directory and indexed
everything beside it, so the same files were in two indexes. In two workspaces measured on
2027-01-01, about a third of the outer project's nodes belonged to a nested project (34% and
36%). In one of them the two sides were joined by 1,125 import edges; the ones sampled were
false, a Python module matched to a TypeScript file of another project.

## Decision

- A subdirectory holding `.eos/id.txt` is a project of its own. `id.txt` is the identity
  `eos init` writes and reconcile keys on. A bare `.eos` is not enough: a notes directory can
  live in one, and unrelated tools create one.
- The scan, the language detection and the tech stack stop there. The scan prints what it left out, and does not
  count the files, because counting would walk the tree it skips.
- `eos impact` on a file of a nested project names that project and the command to run.
- The UI lists nested projects. It used to stop at the outer one.
- `[scan] nested = "include"` keeps one graph, for a monorepo that wants it.

## Alternatives

- **Join the indexes at query time.** It would answer impact across projects, and needs new ids,
  a join in every query and a freshness rule per child. No measured case asked for it.
- **List nested paths in `[scan] ignore`.** It works without code, but every new project needs a
  line, and the outer project cannot say where the files went.

## Consequences

- The first scan after the update shrinks the graph of a project that holds others.
- A real code edge from the outer project into a nested one is no longer in the outer graph.
  `include` brings it back.
- Settings, notes and ledgers are not inherited. `[workspace] root` does that on request.
- A git worktree without its own `id.txt` is still indexed: a `.git` file also marks a submodule,
  which is source. `[scan] ignore` is the answer there.
