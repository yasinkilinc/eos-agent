# Writing for agents

For a skill, a `CLAUDE.md` or `AGENTS.md`, a note, a procedure, a subagent prompt or
a tool's `--help`. The ideas follow Matt Pocock's `writing-for-agents` skill
(github.com/mattpocock/skills, MIT).

## The pointer

A skill's description, a note's title and a "see X" line are **pointers**: their
wording alone decides whether the material behind them is reached.

- Put the word a session would use first.
- One trigger per distinct case. Synonyms for one case are one case written twice.
- Leave out what the material itself says.

When something important is not reached, sharpen its pointer before copying the
material into a file that is always loaded.

## The place

| Who needs it | Where |
|---|---|
| Every session, every time | The always-loaded file, as briefly as it can be said |
| Every run of this document | A step, or a table beside the step |
| Some runs | A second file behind a pointer |
| Anyone, by looking | Nowhere: `--help`, config and directory layout already say it |

Write down what looking does not show: the reason, the unwritten convention, the
trap. A copy of what one command prints goes stale.

## The step

End each step with how to tell that it is done, checkable and complete: "every
changed file is accounted for", where "review the changes" stops anywhere. When
steps are still rushed after that, move the later ones out of sight.

## The sentence

- Say what to do. A ban puts the banned thing in mind; keep it for a hard limit, and
  name the alternative beside it.
- Use one known word for an idea and repeat the word, not its explanation.
- Say each thing in one place.

## The cut

Read it sentence by sentence and delete a sentence, whole, when:

- the model does it anyway;
- it no longer matches the code: a command, column or file that is gone;
- it is said elsewhere;
- it serves a case this document no longer handles.

Then run the document on a real task. Whether a line changes behaviour is measured,
not argued.
