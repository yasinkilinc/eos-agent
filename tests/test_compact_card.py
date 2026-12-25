"""The card that stands in for a compaction result."""

import json

import pytest

from core import compact_card as cc


def _transcript(tmp_path, *records):
    """A transcript as Claude Code writes it: one record a line, no spaces."""
    path = tmp_path / "session.jsonl"
    lines = [json.dumps(record, separators=(",", ":")) + "\n" for record in records]
    path.write_text("".join(lines), encoding="utf-8")
    return str(path)


def user(text, **flags):
    return {"type": "user", "message": {"role": "user", "content": text}, **flags}


def queued(prompt, mode="prompt", origin="human", record=None, **flags):
    """A message that arrived while a turn was running."""
    attachment = {
        "type": "queued_command",
        "prompt": prompt,
        "commandMode": mode,
        "origin": {"kind": origin},
        **flags,
    }
    return {"type": "attachment", "attachment": attachment, **(record or {})}


def skill(name, **flags):
    block = {"type": "tool_use", "name": "Skill", "input": {"skill": name}}
    message = {"role": "assistant", "content": [block]}
    return {"type": "assistant", "message": message, **flags}


def test_only_what_the_user_typed_counts(tmp_path):
    path = _transcript(
        tmp_path,
        user("first"),
        user("meta", isMeta=True),
        user("old summary", isCompactSummary=True),
        user("side", isSidechain=True),
        user("<task-notification>x</task-notification>"),
        user("<command-name>/model</command-name>"),
        user(cc.CARD_HEAD + " earlier card"),
        user([{"type": "tool_result", "tool_use_id": "t", "content": "out"}]),
        user([{"type": "text", "text": "second"}]),
    )
    assert cc.typed_messages(path) == ["first", "second"]


def test_a_message_typed_while_a_turn_runs_counts_in_its_place(tmp_path):
    blocks = [{"type": "text", "text": "as"}, {"type": "text", "text": "blocks"}]
    path = _transcript(
        tmp_path, user("before"), queued(blocks), queued("as text"), user("after")
    )
    assert cc.typed_messages(path) == ["before", "as\nblocks", "as text", "after"]


def test_a_queued_message_nobody_typed_is_left_out(tmp_path):
    no_origin = queued("no origin")
    del no_origin["attachment"]["origin"]
    path = _transcript(
        tmp_path,
        queued("from an agent", origin="peer"),
        queued("a task ended", mode="task-notification"),
        queued("meta", isMeta=True),
        queued("side", record={"isSidechain": True}),
        queued("<system-reminder>x</system-reminder>"),
        queued(cc.CARD_HEAD + " earlier card"),
        queued(" "),
        queued(None),
        no_origin,
        {"type": "attachment", "attachment": '"type":"queued_command"'},
        queued("kept"),
    )
    assert cc.typed_messages(path) == ["kept"]


def test_a_user_row_counts_unless_its_origin_is_not_human(tmp_path):
    path = _transcript(
        tmp_path,
        user("from an agent", origin={"kind": "peer"}),
        user("typed", origin={"kind": "human"}),
        user("no kind", origin={}),
        user("no origin"),
    )
    assert cc.typed_messages(path) == ["typed", "no kind", "no origin"]


def test_an_interruption_is_not_a_message(tmp_path):
    path = _transcript(
        tmp_path,
        user("[Request interrupted by user]"),
        user([{"type": "text", "text": "[Request interrupted by user for tool use]"}]),
        user("why [Request interrupted by user]?"),
    )
    assert cc.typed_messages(path) == ["why [Request interrupted by user]?"]


def _text(*texts):
    return [{"type": "text", "text": text} for text in texts]


def test_a_block_the_ide_adds_is_not_typed(tmp_path):
    opened = "<ide_opened_file>The user opened\nthe file a.py</ide_opened_file>"
    path = _transcript(
        tmp_path,
        user(_text(opened, "fix this")),
        user(_text(f"\n{opened}\n")),
        queued(_text(opened, "and that")),
    )
    assert cc.typed_messages(path) == ["fix this", "and that"]


def test_the_users_own_text_around_an_ide_element_stays(tmp_path):
    own = [
        "what does <ide_x>a</ide_x> mean",
        "<ide_x>a</ide_x> or <ide_x>b</ide_x>",
        "<ide_x>a</ide_y>",
    ]
    whole = "<ide_x>a</ide_x>"
    path = _transcript(tmp_path, *[user(_text(text)) for text in own], user(whole))
    assert cc.typed_messages(path) == [*own, whole]


@pytest.mark.parametrize(
    "tag",
    [
        "local-command-stdout",
        "command-message",
        "bash-input",
        "user-prompt-submit-hook",
    ],
)
def test_what_the_harness_writes_is_not_typed(tmp_path, tag):
    path = _transcript(tmp_path, user(f"<{tag}>x</{tag}>"), user("kept"))
    assert cc.typed_messages(path) == ["kept"]


@pytest.mark.parametrize("answer, end", [("", "SUM"), ("Done.\n\n", "Done.")])
def test_the_card_does_not_end_with_a_newline(tmp_path, answer, end):
    path = _transcript(tmp_path, user("q"))
    card = cc.build(transcript=path, kept_lines=[], summary="SUM\n", last_answer=answer)
    assert card.endswith(end)


def test_skills_are_named_once_in_load_order(tmp_path):
    path = _transcript(
        tmp_path, skill("side", isSidechain=True), skill("b"), skill("a"), skill("b")
    )
    assert cc.loaded_skills(path) == ["b", "a"]


def test_the_card_holds_its_parts_in_order(tmp_path):
    path = _transcript(tmp_path, user("do it"), skill("dev"))
    card = cc.build(
        transcript=path,
        kept_lines=["- open run x-1"],
        summary="SUM",
        last_answer="Done?",
    )
    assert card.startswith(cc.CARD_HEAD) and path in card.splitlines()[0]
    marks = [
        "[1] do it",
        "- open run x-1",
        "Skills loaded earlier: dev.",
        "Summary of the rest:\nSUM",
        "Your last answer, word for word:\nDone?",
    ]
    assert [card.index(m) for m in marks] == sorted(card.index(m) for m in marks)


def test_a_long_message_keeps_its_head(tmp_path):
    path = _transcript(tmp_path, user("a" * 600_000))
    card = cc.build(transcript=path, kept_lines=[], summary="S", last_answer="")
    cut = " … (cut: 600,000 characters, the rest is in the transcript)"
    assert "a" * 1_500 + cut in card
    assert "a" * 1_501 not in card and len(card) < 3_000


def test_the_oldest_messages_leave_when_the_total_is_over(tmp_path):
    path = _transcript(tmp_path, *[user(f"{i}" + "x" * 1_990) for i in range(6)])
    card = cc.build(transcript=path, kept_lines=[], summary="S", last_answer="")
    assert "(2 earlier messages left out: read them in the transcript.)" in card
    assert "[3] 2x" in card and "[2] 1x" not in card and "[6] 5x" in card


def test_one_message_left_out_is_counted_in_the_singular(tmp_path):
    path = _transcript(tmp_path, *[user(f"{i}" + "x" * 1_990) for i in range(5)])
    card = cc.build(transcript=path, kept_lines=[], summary="S", last_answer="")
    assert "(1 earlier message left out: read it in the transcript.)" in card
    assert "[2] 1x" in card and "[1] 0x" not in card


def test_a_long_last_answer_keeps_its_end(tmp_path):
    card = cc.build(
        transcript=_transcript(tmp_path, user("q")),
        kept_lines=[],
        summary="S",
        last_answer="h" * 5_000 + "Shall I push?",
    )
    assert card.endswith("Shall I push?") and "h" * 4_001 not in card
    assert "(cut: the first 1,013 characters are in the transcript) … h" in card


def test_empty_sections_are_left_out(tmp_path):
    path = _transcript(tmp_path, user("q"))
    card = cc.build(transcript=path, kept_lines=[], summary="S", last_answer="")
    assert "kept across" not in card
    assert "Skills loaded" not in card
    assert "last answer" not in card


def test_no_card_without_a_transcript_or_a_summary(tmp_path):
    missing = str(tmp_path / "none.jsonl")
    assert cc.typed_messages(missing) == [] and cc.loaded_skills(missing) == []
    path = _transcript(tmp_path, user("q"))
    for transcript, summary in ((missing, "S"), (path, "  ")):
        card = cc.build(
            transcript=transcript, kept_lines=[], summary=summary, last_answer=""
        )
        assert card == ""


def test_a_readable_transcript_without_messages_still_gives_a_card(tmp_path):
    path = _transcript(tmp_path)
    card = cc.build(transcript=path, kept_lines=[], summary="S", last_answer="")
    assert card.endswith("Summary of the rest:\nS") and "typed" not in card


def test_a_broken_line_is_skipped(tmp_path):
    path = _transcript(tmp_path, user("kept"))
    with open(path, "a", encoding="utf-8") as handle:
        handle.write('{"type":"user", broken\n')
    assert cc.typed_messages(path) == ["kept"]


def test_a_record_of_another_shape_is_skipped(tmp_path):
    path = _transcript(
        tmp_path,
        ['"type":"user"', {"type": "user"}],
        {"type": "user", "message": "text"},
        user(None),
        user(["text", {"type": "text", "text": None}]),
        skill(None),
        {"type": "assistant", "message": {"content": [{"name": "Skill", "input": 1}]}},
        user("kept"),
        skill("dev"),
    )
    with open(path, "a", encoding="utf-8") as handle:
        handle.write('{"type":"user","x":' + "[" * 200_000 + "\n")
    assert cc.typed_messages(path) == ["kept"]
    assert cc.loaded_skills(path) == ["dev"]


def test_a_blank_block_adds_no_line_to_a_message(tmp_path):
    texts = ["<ide_opened_file>a.py</ide_opened_file>", "", "fix it"]
    blocks = [{"type": "text", "text": text} for text in texts]
    path = _transcript(tmp_path, user(blocks), queued(blocks))
    assert cc.typed_messages(path) == ["fix it", "fix it"]


KEPT_LINE = (
    "The messages after this summary are the most recent messages from before "
    "compaction, kept verbatim. The summary was written without seeing them, so "
    "something it says has not happened yet may already have happened in them."
)


def _summary_in_card(tmp_path, summary):
    path = _transcript(tmp_path, user("q"))
    card = cc.build(transcript=path, kept_lines=[], summary=summary, last_answer="")
    return card.partition("Summary of the rest:\n")[2]


@pytest.mark.parametrize("end", ["", "\n", f"\n\n{KEPT_LINE}\n"])
def test_the_line_about_kept_messages_is_dropped_at_the_end(tmp_path, end):
    summary = f"First.\n\nSecond.\n\n{KEPT_LINE}{end}"
    assert _summary_in_card(tmp_path, summary) == "First.\n\nSecond."


@pytest.mark.parametrize(
    "summary",
    [
        "First.\n\nSecond.",
        f"First.\n\n{KEPT_LINE}\n\nSecond.",
        f"First.\n\nThe harness wrote: {KEPT_LINE}",
        f"First.\n\nThe harness wrote:\n{KEPT_LINE}",
    ],
    ids=["without it", "in the middle", "in a sentence", "in a longer paragraph"],
)
def test_the_rest_of_the_summary_stays_as_it_is(tmp_path, summary):
    assert _summary_in_card(tmp_path, summary) == summary


def test_no_card_from_the_line_about_kept_messages_alone(tmp_path):
    path = _transcript(tmp_path, user("q"))
    assert not cc.build(
        transcript=path, kept_lines=[], summary=KEPT_LINE, last_answer=""
    )


def builtin_command(name, args="", **flags):
    """The row of a built-in command: its name first."""
    parts = [
        f"<command-name>/{name}</command-name>",
        f"<command-message>{name}</command-message>",
        f"<command-args>{args}</command-args>",
    ]
    return user("\n            ".join(parts), **flags)


def skill_command(name, args="", **flags):
    """The row of a skill or a custom command: its message first."""
    parts = [
        f"<command-message>{name}</command-message>",
        f"<command-name>/{name}</command-name>",
    ]
    if args:
        parts.append(f"<command-args>{args}</command-args>")
    return user("\n".join(parts), **flags)


def test_a_slash_command_counts_with_what_was_typed_after_it(tmp_path):
    task = "build the export, <b>CSV</b> only\n\nno </command-args> in it"
    in_a_block = [{"type": "text", "text": skill_command("x:y", "z")["message"]["content"]}]
    path = _transcript(
        tmp_path,
        user("before"),
        skill_command("design", task),
        user(in_a_block),
        builtin_command("model", "opus"),
        user("after"),
    )
    typed = ["before", f"/design {task}", "/x:y z", "/model opus", "after"]
    assert cc.typed_messages(path) == typed


def test_a_slash_command_that_says_nothing_is_left_out(tmp_path):
    path = _transcript(
        tmp_path,
        skill_command("design"),
        builtin_command("clear"),
        builtin_command("model", " \n"),
        builtin_command("compact", "Keep the plan."),
        skill_command("design", "from a plugin", origin={"kind": "plugin"}),
        skill_command("design", "meta", isMeta=True),
        skill_command("design", "side", isSidechain=True),
    )
    assert cc.typed_messages(path) == []


def test_a_long_slash_command_keeps_its_head(tmp_path):
    path = _transcript(tmp_path, skill_command("design", "a" * 3_000))
    card = cc.build(transcript=path, kept_lines=[], summary="S", last_answer="")
    head = "[1] /design " + "a" * (cc.MESSAGE_HEAD - len("/design "))
    assert f"{head} … (cut: 3,008 characters" in card


def test_a_skill_loaded_by_its_slash_command_is_named(tmp_path):
    path = _transcript(
        tmp_path,
        skill("a"),
        skill_command("tools:design"),
        skill_command("b", "do it"),
        skill_command("a"),
        builtin_command("model", "opus"),
        skill_command("meta", isMeta=True),
        skill_command("side", isSidechain=True),
    )
    assert cc.loaded_skills(path) == ["a", "tools:design", "b"]
