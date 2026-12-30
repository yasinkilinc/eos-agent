"""The hooks ask for a compaction at the end of a finished step: `stop` decides,
`eos hook compact-due` hands the request out once."""

import datetime
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core import compact_card, executions, hooks, mail, report, sessions, work

REPO = Path(__file__).resolve().parents[1]
EOS = [sys.executable, str(REPO / "core" / "eos.py")]
LIMITS = "step_compact_tokens = 100000\nstep_compact_max_tokens = 150000\n"
STATE_KEYS = {"turn", "step", "compact_due", "compact_taken", "compact_done"}


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    assert (
        subprocess.run(
            EOS + ["init", str(root), "--no-ai"], capture_output=True
        ).returncode
        == 0
    )
    monkeypatch.setenv("EOS_STATE_DIR", str(tmp_path / "state"))
    for name in (
        "EOS_HOOK_STATE_DIR",
        "EOS_EXECUTION",
        "EOS_EXECUTION_LEDGER",
        "CLAUDE_CODE_SESSION_ATTENDED",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    return root


def _hooks_config(project, text):
    config = project / ".eos" / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\n[hooks]\n" + text, encoding="utf-8"
    )


def _transcript(project, tokens):
    path = project.parent / "t.jsonl"
    path.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "usage": {
                        "input_tokens": 0,
                        "cache_read_input_tokens": tokens,
                        "cache_creation_input_tokens": 0,
                    }
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return str(path)


class Session:
    """The events of one session, in the shapes Claude Code sends them."""

    def __init__(self, project, monkeypatch, capsys):
        self.root, self.monkeypatch, self.capsys, self.extra = (
            project,
            monkeypatch,
            capsys,
            (),
        )

    def hook(self, event, **fields):
        payload = {"session_id": "s1", "cwd": str(self.root), **fields}
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        assert hooks.main([event, *self.extra]) == 0
        captured = self.capsys.readouterr()
        assert captured.err == ""
        return captured.out

    def prompt(self, text="carry on with the order flow"):
        self.hook("user-prompt", prompt=text)

    def bash(
        self, command="git commit -m x", event="post-tool", tool_input=None, **fields
    ):
        return self.hook(
            event,
            tool_name="Bash",
            tool_input={"command": command, **(tool_input or {})},
            **fields,
        )

    def stop(self, tokens, **fields):
        return self.hook(
            "stop",
            **{
                "transcript_path": _transcript(self.root, tokens),
                "permission_mode": "default",
                "last_assistant_message": "The change is committed.",
                "background_tasks": [],
                **fields,
            },
        )

    def due(self, accepts="card"):
        """`accepts`: what the module can use; None is a module that does not say."""
        return self.hook("compact-due", **({"accepts": accepts} if accepts else {}))


@pytest.fixture
def session(project, monkeypatch, capsys):
    return Session(project, monkeypatch, capsys)


def test_a_commit_past_the_soft_limit_is_due_once(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    assert session.stop(120_000) == ""
    assert json.loads(session.due()) == {
        "instructions": "A step just finished. Keep what the next step needs."
    }
    assert session.due() == ""
    assert [line for line in hooks._state("s1") if STATE_KEYS & set(line)] == [
        {"turn": True},
        {"step": True},
        {"compact_due": 120_000, "why": "step"},
        {"compact_taken": 120_000},
    ]


def test_a_turn_without_a_step_is_due_only_past_the_hard_limit(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash("git status")
    session.stop(140_000)
    assert session.due() == ""
    session.stop(160_000)
    assert json.loads(session.due()) == {
        "instructions": "The context is large and work may be unfinished. Keep what the next action needs."
    }
    assert {"compact_due": 160_000, "why": "size"} in hooks._state("s1")


def test_nothing_is_due_with_the_settings_off(project, session, monkeypatch):
    def read(transcript):
        raise AssertionError("the off path read the transcript")

    monkeypatch.setattr(hooks, "_context_tokens", read)
    session.prompt()
    session.bash()
    session.stop(400_000)
    session.hook("post-compact", compact_summary="x")
    assert session.due() == ""
    assert not [line for line in hooks._state("s1") if STATE_KEYS & set(line)]


def test_a_failed_commit_is_no_step(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash(event="post-tool-failure", error="Exit code 1")
    session.stop(120_000)
    assert session.due() == ""


def test_a_command_started_in_the_background_is_no_step(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash("git push", tool_input={"run_in_background": True})
    session.stop(120_000)
    assert session.due() == ""


def test_a_step_of_the_previous_turn_does_not_count(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.prompt("and now the next thing")
    session.stop(120_000)
    assert session.due() == ""


def test_a_harness_notice_starts_no_new_turn(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(120_000, background_tasks=[{"id": "b1"}])
    assert session.due() == ""
    session.prompt("<task-notification>b1 finished</task-notification>")
    session.stop(121_000)
    assert "instructions" in session.due()


def test_a_running_background_task_waits(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(160_000, background_tasks=[{"id": "b1"}])
    assert session.due() == ""


# The entries Claude Code 2.1.358 sent in a recorded Stop payload.
MONITOR = {"id": "m1", "type": "monitor", "status": "running", "description": "follow",
           "command": "sleep 40"}
SHELL = {"id": "b1", "type": "shell", "status": "running", "description": "build",
         "command": "sleep 35"}


def test_a_watcher_does_not_hold_compaction_past_the_hard_limit(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.stop(160_000, background_tasks=[MONITOR])
    assert "instructions" in session.due()


def test_a_watcher_still_holds_a_finished_step_under_the_hard_limit(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(120_000, background_tasks=[MONITOR])
    assert session.due() == ""
    assert {"compact_due": None, "refused": "background"} in hooks._state("s1")


@pytest.mark.parametrize("other", [SHELL, {"id": "a1", "type": "subagent"}, {"id": "x"}])
def test_other_work_beside_a_watcher_holds_past_the_hard_limit(project, session, other):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.stop(160_000, background_tasks=[MONITOR, other])
    assert session.due() == ""
    assert {"compact_due": None, "refused": "background"} in hooks._state("s1")


def test_a_refusal_is_recorded_as_one_word(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.stop(160_000, last_assistant_message="Shall I push it?")
    assert hooks._state("s1")[-1].keys() - {"at", "ts"} == {"compact_due", "refused"}
    assert hooks._state("s1")[-1]["refused"] == "question"
    session.stop(90_000, last_assistant_message="Shall I push it?")
    assert "refused" not in hooks._state("s1")[-1]


def test_a_blocked_stop_past_a_limit_records_it(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    executions.start(project, "a run", session="s1")
    assert json.loads(session.stop(160_000))["decision"] == "block"
    assert {"compact_due": None, "refused": "blocked"} in hooks._state("s1")


def test_a_plan_mode_turn_asks_for_nothing(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(160_000, permission_mode="plan")
    assert session.due() == ""


def test_a_final_message_that_asks_the_user_waits_for_the_answer(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(
        160_000, last_assistant_message="The change is committed.\n\nShall I push it?"
    )
    assert session.due() == ""


def test_a_blocked_stop_asks_for_nothing_and_a_later_stop_replaces_it(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(120_000)  # due, but nobody took it
    run = executions.start(project, "a run", session="s1")
    assert (
        json.loads(session.stop(121_000))["decision"] == "block"
    )  # the open run holds the turn
    assert session.due() == ""
    executions.finish(project, run.id, outcome="ok")
    session.stop(122_000)
    session.stop(123_000, background_tasks=[{"id": "b1"}])
    assert session.due() == ""  # the newest stop's answer counts
    session.stop(124_000)
    assert "instructions" in session.due()


@pytest.mark.parametrize("extra", ["", "compact = false\n"])
def test_no_second_request_until_a_compaction_or_30k_growth(project, session, extra):
    _hooks_config(project, LIMITS + extra)
    session.prompt()
    session.bash()
    session.stop(110_000)
    assert "instructions" in session.due()
    session.stop(139_999)
    assert session.due() == ""
    session.stop(140_000)
    assert "instructions" in session.due()
    session.stop(145_000)
    assert session.due() == ""
    session.hook("post-compact", compact_summary="x")
    session.bash()
    session.stop(120_000)
    assert "instructions" in session.due()


def test_a_compaction_uses_up_the_step(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(120_000)
    assert "instructions" in session.due()
    session.hook("post-compact", compact_summary="x")
    session.stop(40_000)
    session.prompt("<task-notification>b1 finished</task-notification>")
    session.bash("git status")
    session.stop(105_000)
    assert session.due() == ""


def test_a_new_turn_drops_a_request_nobody_took(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(120_000)
    session.prompt("and now the next thing")
    assert session.due() == ""


def test_a_compaction_drops_a_request_nobody_took(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(120_000)
    session.hook("post-compact", compact_summary="x")
    assert session.due() == ""


def test_a_subagents_compaction_is_not_the_sessions(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(110_000)
    assert "instructions" in session.due()
    session.hook(
        "post-compact", agent_id="a1", agent_type="general-purpose", compact_summary="x"
    )
    session.stop(120_000)
    assert session.due() == ""


def test_devin_and_subagents_never_ask(project, session):
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash(agent_id="a1", agent_type="general-purpose")
    session.stop(120_000)  # a subagent's commit is no step
    assert session.due() == ""
    session.stop(160_000, agent_id="a1", agent_type="general-purpose")
    assert session.due() == ""
    session.extra = ("--host", "devin")
    session.prompt()
    session.bash()
    session.stop(160_000)
    assert session.due() == ""


def test_an_unattended_session_never_asks(project, session, monkeypatch):
    _hooks_config(project, LIMITS)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "0")
    session.prompt()
    session.bash()
    session.stop(160_000)
    assert session.due() == ""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "1")
    session.stop(160_000)
    assert "instructions" in session.due()


def test_a_missing_or_unknown_session_gets_nothing(project, session):
    _hooks_config(project, LIMITS)
    assert session.hook("compact-due", session_id="never-seen") == ""
    assert session.hook("compact-due", session_id=None) == ""


def test_a_failing_decision_leaves_the_stop_as_it_was(project, session, monkeypatch):
    folded = []
    monkeypatch.setattr(
        hooks, "_fold_usage", lambda root, hook: folded.append(hook.session)
    )
    _hooks_config(project, LIMITS)
    session.prompt()
    session.bash()
    session.stop(120_000)
    broken = project.parent / "broken.jsonl"
    broken.write_text(
        json.dumps(
            {"type": "assistant", "message": 'a text naming "usage"', "usage": 1}
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(AttributeError):
        hooks._context_tokens(str(broken))
    assert session.stop(0, transcript_path=str(broken)) == ""
    assert session.due() == ""  # the earlier request is gone too
    executions.start(project, "a run", session="s1")
    assert (
        json.loads(session.stop(0, transcript_path=str(broken)))["decision"] == "block"
    )
    assert folded == ["s1"] * 3


def test_a_project_names_its_own_steps(project, session):
    _hooks_config(
        project, LIMITS + "step_compact_commands = ['deploy\\.sh\\s+release']\n"
    )
    session.prompt()
    session.bash("scripts/deploy.sh release")
    session.stop(120_000)
    assert "instructions" in session.due()


def test_a_step_pattern_python_cannot_compile_keeps_the_clipped_output(
    project, session
):
    _hooks_config(
        project,
        LIMITS
        + "bash_clip_chars = 200\nstep_compact_commands = ['a{99999999999}']\n",
    )
    response = {"stdout": "line\n" * 500, "stderr": "", "interrupted": False}
    out = session.bash("make all", tool_response=response)
    updated = json.loads(out)["hookSpecificOutput"]["updatedToolOutput"]
    assert "[clipped: full output in" in updated["stdout"]


def test_a_wrong_type_in_the_settings_keeps_the_default(project):
    config = project / ".eos" / "config.toml"
    names = ("step_compact_tokens", "step_compact_max_tokens", "step_compact_commands")
    assert [hooks.settings(project)[name] for name in names] == [0, 0, []]
    config.write_text(
        '[hooks]\nstep_compact_tokens = "100000"\nstep_compact_max_tokens = true\n'
        'step_compact_commands = "make"\n',
        encoding="utf-8",
    )
    assert [hooks.settings(project)[name] for name in names] == [0, 0, []]
    config.write_text(
        '[hooks]\nstep_compact_commands = ["make", 3]\n', encoding="utf-8"
    )
    assert hooks.settings(project)["step_compact_commands"] == ["make"]


def test_the_compact_instructions_drop_hook_text(session):
    lines = session.hook("pre-compact", trigger="auto").splitlines()
    assert "Drop hook and reminder text: the hooks send it again." in lines


# --- the card: EOS's own result for a compaction it asked for ---

CARD = "step_compact_tokens = 1000\nstep_compact_max_tokens = 1001\ncompact_card = true\n"
TODAYS_TEXT = "Keep, word for word"
CARD_TEXT = """\
EOS adds after your summary, word for word: every message the user typed, the open run, \
the held work items and the changed files. Leave them out of the summary: under \
"All user messages" write only "in the card", and under files name only what the next \
step needs.
Keep: the step in flight and its next action, the user's decisions including answers to \
questions you asked, open questions, what was concluded with the path:line it rests on, \
failed tries, what is pending.
Drop raw tool output and file contents: they are on disk and can be read again.
Drop hook and reminder text: the hooks send it again.
"""


def _records(project, *records):
    """Records added to the session's transcript, written as Claude Code does."""
    with open(project.parent / "t.jsonl", "a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")


def _typed(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def _skill(name):
    block = {"type": "tool_use", "name": "Skill", "input": {"skill": name}}
    return {"type": "assistant", "message": {"role": "assistant", "content": [block]}}


def _finished_step(session):
    session.prompt()
    session.bash()
    session.stop(2_000)


def _pre_compact(session, instructions=None, trigger="manual"):
    """`instructions`: the text after `/compact`, null when there is none."""
    return session.hook(
        "pre-compact", trigger=trigger, custom_instructions=instructions
    )


def _own_pre_compact(session):
    """The `/compact` the plugin's module runs, with the text `compact-due` gave it."""
    return _pre_compact(session, hooks.COMPACT_INSTRUCTIONS["step"])


def _compacted(session, summary="SUM"):
    """The events between the request and the card, in Claude Code's order."""
    _own_pre_compact(session)
    session.hook("session-start", source="compact")
    session.hook("post-compact", trigger="manual", compact_summary=summary)


def _card(session, **fields):
    return session.hook(
        "compact-card",
        **{"compact_summary": "SUM", "last_assistant_message": "Done.", **fields},
    )


def test_compact_due_names_the_card_when_it_is_on(project, session):
    _hooks_config(project, CARD)
    _finished_step(session)
    assert json.loads(session.due()) == {
        "instructions": hooks.COMPACT_INSTRUCTIONS["step"],
        "result": "card",
    }
    assert [line for line in hooks._state("s1") if STATE_KEYS & set(line)][2:] == [
        {
            "compact_due": 2_000,
            "why": "step",
            "transcript": str(project.parent / "t.jsonl"),
        },
        {"compact_taken": 2_000, "result": "card"},
    ]


def test_compact_due_has_no_result_with_the_setting_off(project, session):
    _hooks_config(project, CARD.replace("true", "false"))
    _finished_step(session)
    assert json.loads(session.due()) == {
        "instructions": hooks.COMPACT_INSTRUCTIONS["step"]
    }


def test_compact_due_has_no_result_without_a_readable_transcript(project, session):
    _hooks_config(project, CARD)
    _finished_step(session)
    (project.parent / "t.jsonl").unlink()
    assert json.loads(session.due()) == {
        "instructions": hooks.COMPACT_INSTRUCTIONS["step"]
    }
    assert _own_pre_compact(session).startswith(TODAYS_TEXT)


@pytest.mark.parametrize("accepts", [None, "something else"])
def test_a_module_that_does_not_know_the_card_gets_todays_compaction(
    project, session, accepts
):
    """The program and the plugin update apart: nobody would ask for the card."""
    _hooks_config(project, CARD)
    _finished_step(session)
    assert json.loads(session.due(accepts)) == {
        "instructions": hooks.COMPACT_INSTRUCTIONS["step"]
    }
    assert {"compact_taken": 2_000} in hooks._state("s1")
    assert _own_pre_compact(session).startswith(TODAYS_TEXT)
    session.hook("post-compact", trigger="manual", compact_summary="SUM")
    assert _card(session) == ""


def test_the_card_does_nothing_without_step_compaction(project, session):
    _hooks_config(project, "compact_card = true\n")
    _finished_step(session)
    assert session.due() == ""
    assert _own_pre_compact(session).startswith(TODAYS_TEXT)
    assert _card(session) == ""


def test_pre_compact_tells_the_summariser_what_the_card_adds(project, session):
    _hooks_config(project, CARD)
    _finished_step(session)
    session.due()
    executions.start(project, "a run", session="s1")
    out = _own_pre_compact(session)
    assert out.startswith("EOS adds after your summary")
    assert "- open run" not in out
    assert len(out.splitlines()) == 4
    session.hook("post-compact", trigger="manual", compact_summary="SUM")
    [counted] = [line for line in hooks._state("s1") if "compacted" in line]
    assert counted["missing"] == []


def test_the_card_text_reaches_the_harness_as_it_is_written(
    project, session, tmp_path, monkeypatch
):
    """The way the harness gets it: the plugin's shell entry prints the engine's text."""
    _hooks_config(project, CARD)
    _finished_step(session)
    session.due()
    launcher = tmp_path / "bin" / "eos"
    launcher.parent.mkdir()
    launcher.write_text(f'#!/bin/sh\nexec "{EOS[0]}" "{EOS[1]}" "$@"\n')
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", f"{launcher.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("CLAUDE_PLUGIN_DATA", raising=False)
    payload = {
        "session_id": "s1",
        "cwd": str(project),
        "trigger": "manual",
        "custom_instructions": hooks.COMPACT_INSTRUCTIONS["step"],
    }
    done = subprocess.run(
        ["sh", str(REPO / "plugin" / "hooks" / "eos-hook"), "pre-compact"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout == CARD_TEXT


def test_pre_compact_knows_a_compact_asked_for_its_size(project, session):
    _hooks_config(project, CARD)
    session.prompt()
    session.stop(2_000)
    due = json.loads(session.due())
    assert due == {
        "instructions": hooks.COMPACT_INSTRUCTIONS["size"],
        "result": "card",
    }
    out = _pre_compact(session, due["instructions"])
    assert out.startswith("EOS adds after your summary")


def test_pre_compact_is_unchanged_for_a_typed_compact(project, session):
    _hooks_config(project, CARD)
    _finished_step(session)
    assert _pre_compact(session).startswith(TODAYS_TEXT)
    assert "card" in session.due()
    session.prompt("and now the next thing")
    assert _pre_compact(session).startswith(TODAYS_TEXT)


def test_pre_compact_needs_a_card_still_to_come(project, session):
    """EOS's own text alone is not enough: a turn, a compaction or a newer stop
    ends the wait."""
    _hooks_config(project, CARD)
    _finished_step(session)
    assert _own_pre_compact(session).startswith(TODAYS_TEXT)
    assert "card" in session.due()
    session.prompt("and now the next thing")
    assert _own_pre_compact(session).startswith(TODAYS_TEXT)
    session.bash()
    session.stop(40_000)
    assert "card" in session.due()
    _compacted(session)
    assert _own_pre_compact(session).startswith(TODAYS_TEXT)
    session.bash()
    session.stop(2_000)
    assert "card" in session.due()
    session.stop(2_100)
    assert _own_pre_compact(session).startswith(TODAYS_TEXT)


@pytest.mark.parametrize("started", [True, False])
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"instructions": "keep the parser notes"},
        {"trigger": "auto"},
    ],
    ids=["typed", "typed with text", "auto"],
)
def test_pre_compact_is_unchanged_after_eos_own_compact_failed(
    project, session, started, payload
):
    """Cancelled or failed, it writes no `compact_done`; or it never started."""
    _hooks_config(project, CARD)
    _finished_step(session)
    assert "card" in session.due()
    if started:
        assert _own_pre_compact(session).startswith("EOS adds after your summary")
    assert _pre_compact(session, **payload).startswith(TODAYS_TEXT)


def test_compact_card_builds_the_card(project, session):
    _hooks_config(project, CARD)
    _finished_step(session)
    _records(project, _typed("build the parser"), _skill("dev"), _typed("then test it"))
    session.due()
    run = executions.start(project, "a run", session="s1")
    _compacted(session)
    out = _card(session, last_assistant_message="The parser is committed.")
    assert out.startswith(compact_card.CARD_HEAD)
    for part in (
        "[1] build the parser",
        "[2] then test it",
        f'- open run {run.id} "a run"',
        "Skills loaded earlier: dev.",
        "Summary of the rest:\nSUM",
        "The parser is committed.",
    ):
        assert part in out


def test_compact_card_records_its_size(project, session):
    _hooks_config(project, CARD)
    _finished_step(session)
    session.due()
    _compacted(session)
    card = _card(session, compact_summary="a summary").removesuffix("\n")
    assert hooks._state("s1")[-1] == {"card": len(card), "card_summary": 9}


def test_compact_card_can_be_printed_whatever_the_transcript_holds(project, session):
    _hooks_config(project, CARD)
    _finished_step(session)
    _records(project, _typed("half an emoji \ud83d here"))
    session.due()
    _compacted(session)
    out = _card(session, compact_summary="S \ud83d", last_assistant_message="A \ud83d")
    assert "[1] half an emoji ? here" in out
    assert "S ?" in out and "A ?" in out


def test_compact_card_without_a_last_answer(project, session):
    _hooks_config(project, CARD)
    _finished_step(session)
    session.due()
    _compacted(session)
    out = _card(session, last_assistant_message=None)
    assert out.endswith("Summary of the rest:\nSUM\n")


@pytest.mark.parametrize(
    "case", ["off", "blank", "no summary", "subagent", "devin", "no file", "not asked"]
)
def test_compact_card_is_silent_when_it_may_not_run(project, session, case):
    _hooks_config(project, CARD)
    _finished_step(session)
    if case != "not asked":
        assert "card" in session.due()
    _compacted(session)
    fields = {}
    if case == "off":
        config = project / ".eos" / "config.toml"
        text = config.read_text(encoding="utf-8")
        config.write_text(
            text.replace("compact_card = true", "compact_card = false"),
            encoding="utf-8",
        )
    elif case == "blank":
        fields = {"compact_summary": " \n"}
    elif case == "no summary":
        fields = {"compact_summary": None}
    elif case == "subagent":
        fields = {"agent_id": "a1"}
    elif case == "devin":
        session.extra = ("--host", "devin")
    elif case == "no file":
        (project.parent / "t.jsonl").unlink()
    assert _card(session, **fields) == ""
    assert not [line for line in hooks._state("s1") if "card" in line]


def test_compact_card_reads_the_state_and_the_transcript_once(
    project, session, monkeypatch
):
    _hooks_config(project, CARD)
    _finished_step(session)
    session.due()
    _compacted(session)
    transcript = str(project.parent / "t.jsonl")
    state = str(hooks._state_file("s1"))
    read = []
    real_open = io.open

    def counting(file, mode="r", *args, **kwargs):
        if str(file) in (state, transcript) and "r" in mode:
            read.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", counting)
    monkeypatch.setattr(io, "open", counting)  # what `Path.read_text` calls
    assert _card(session).startswith(compact_card.CARD_HEAD)
    assert sorted(read) == sorted([state, transcript])


NOTE = "Order flow retries twice"
PROMPT = "carry on with the order flow retries"


@pytest.fixture
def noted(project):
    """A project whose session brief and prompt brief share a section: a note
    that matches both the branch and the prompt."""
    git = ["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@t"]
    branch = "feature/order-flow-retries"
    for args in (
        ["init", "-q", "-b", branch],
        ["commit", "-q", "--allow-empty", "-m", "x"],
    ):
        subprocess.run(git + args, check=True)
    note = ["--kind", "finding", "--title", NOTE, "--tags", "order,flow"]
    body = ["--body", "The order flow retries twice before it fails."]
    subprocess.run(
        EOS + ["note", "add", str(project), *note, *body],
        check=True,
        capture_output=True,
    )
    _hooks_config(project, CARD)
    return project


def test_the_brief_comes_back_after_a_card(noted, session):
    _finished_step(session)
    session.due()
    _compacted(session)
    assert hooks._delivered("s1")
    injected = hooks._state_dir() / "s1.inject.json"
    injected.write_text("{}", encoding="utf-8")
    assert _card(session).startswith(compact_card.CARD_HEAD)
    forgotten = not injected.exists()
    out = session.hook("user-prompt", prompt=PROMPT)
    assert NOTE in out
    assert "As given earlier" not in out
    assert forgotten


def test_the_brief_stays_delivered_without_a_card(noted, session):
    _finished_step(session)
    session.due()
    _compacted(session)
    assert _card(session, compact_summary=" ") == ""
    out = session.hook("user-prompt", prompt=PROMPT)
    assert NOTE not in out
    assert "As given earlier in this conversation: RELATED NOTES" in out


# The report's own heading: the brief lists a parked item too.
REPORTED = "WAITING (1)"


def _news(project):
    """A parked item, and no report that has shown it."""
    past = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
    report.note_shown(project, at=past)
    item = work.open_item(project, "Fresh wait").id
    fields = {"until": "vpn", "check": "x", "resume": "y"}
    work.append(project, work.EVENT_BLOCK, item, **fields)


def test_a_report_waits_while_a_card_is_awaited(project, session):
    """The card stands in for the text of this session start."""
    _hooks_config(project, CARD)
    _finished_step(session)
    session.due()
    _news(project)
    _own_pre_compact(session)
    assert REPORTED not in session.hook("session-start", source="compact")
    session.hook("post-compact", trigger="manual", compact_summary="SUM")
    assert _card(session)
    assert REPORTED in session.hook("user-prompt", prompt=PROMPT)
    assert REPORTED not in session.hook("user-prompt", prompt="and now the next thing")


def test_a_report_is_shown_after_a_compaction_without_a_card(project, session):
    _hooks_config(project, CARD.replace("true", "false"))
    _finished_step(session)
    session.due()
    _news(project)
    _own_pre_compact(session)
    assert REPORTED in session.hook("session-start", source="compact")


MAIL = "the build is green"


def _message(session):
    """A message from another session, waiting for this one."""
    session.hook("session-start", source="startup")  # registers it
    fields = {"host": "", "cwd": "/w", "project_root": "/w", "branch": "main"}
    sessions.register("sender-1", agent="claude", display_name="writer", **fields)
    mail.send("sender-1", "s1", MAIL)


@pytest.mark.parametrize("summary", ["SUM", " "], ids=["card", "no card"])
def test_a_message_waits_while_a_card_is_awaited(project, session, summary):
    _hooks_config(project, CARD)
    _finished_step(session)
    session.due()
    _message(session)
    _own_pre_compact(session)
    assert MAIL not in session.hook("session-start", source="compact")
    session.hook("post-compact", trigger="manual", compact_summary="SUM")
    assert bool(_card(session, compact_summary=summary)) == (summary == "SUM")
    assert MAIL in session.hook("user-prompt", prompt=PROMPT)
    assert MAIL not in session.hook("user-prompt", prompt="and now the next thing")


def test_a_message_is_handed_out_after_a_compaction_without_a_card(project, session):
    _hooks_config(project, CARD.replace("true", "false"))
    _finished_step(session)
    session.due()
    _message(session)
    _own_pre_compact(session)
    assert MAIL in session.hook("session-start", source="compact")
