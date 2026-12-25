"""The hooks ask for a compaction at the end of a finished step: `stop` decides,
`eos hook compact-due` hands the request out once."""

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from core import executions, hooks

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

    def due(self):
        return self.hook("compact-due")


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
