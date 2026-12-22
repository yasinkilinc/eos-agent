"""A commit does not undo the check that passed on the same files (ADR-028).

Measured on a host: 113 of 117 runs labelled `claimed` were waiting for one
scope. In 18 the check had passed and the commit after it reported the same
files as changed again; in 70 every change was one a git command reported, and
the check that ran before the commit had left no event.
"""

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from core import executions, hooks

EOS = [sys.executable, str(Path(__file__).resolve().parents[1] / "core" / "eos.py")]
SCOPES = """
[[scope]]
name = "tools"
paths = ["tools/**/*.sh"]
passes = ['tests/run\\.sh']
run = "tests/run.sh"
"""


def _git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def root(tmp_path, monkeypatch):
    path = tmp_path / "proj"
    (path / "tools").mkdir(parents=True)
    _git(path, "init", "-q")
    assert (
        subprocess.run(
            EOS + ["init", str(path), "--no-ai"], capture_output=True
        ).returncode
        == 0
    )
    knowledge = path / ".eos" / "knowledge"
    knowledge.mkdir(parents=True, exist_ok=True)
    (knowledge / "verify.toml").write_text(SCOPES, encoding="utf-8")
    (path / "tools" / "a.sh").write_text("echo 1\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "base")
    monkeypatch.setenv("EOS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    for name in ("EOS_HOOK_STATE_DIR", "EOS_EXECUTION", "EOS_EXECUTION_LEDGER"):
        monkeypatch.delenv(name, raising=False)
    executions.start(path, "a run", session="s1")
    return path


@pytest.fixture
def bash(root, monkeypatch, capsys):
    calls = iter(range(1, 100))

    def call(command, duration_ms=10):
        payload = {
            "session_id": "s1",
            "cwd": str(root),
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_use_id": f"t{next(calls)}",
            "duration_ms": duration_ms,
        }
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        assert hooks.main(["post-tool"]) == 0
        capsys.readouterr()

    call("git tag baseline")
    return call


def _write(root, text):
    """A file written by a program no hook sees."""
    (root / "tools" / "a.sh").write_text(text)
    time.sleep(0.05)


def _commit(root, bash):
    _git(root, "commit", "-qam", "change")
    bash("git commit -qam change")


def _outcome(root):
    return executions.outcome_source(root, executions.load(root)[-1])


def test_a_commit_after_the_check_leaves_the_run_verified(root, bash):
    _write(root, "echo 2\n")
    bash("tests/run.sh")
    _commit(root, bash)

    assert _outcome(root) == ("verified", [])


def test_a_file_written_after_the_check_is_still_claimed_when_committed(root, bash):
    _write(root, "echo 2\n")
    bash("tests/run.sh")
    _write(root, "echo 3\n")
    _commit(root, bash)

    assert _outcome(root) == ("claimed", ["tools"])


def test_a_file_written_while_the_check_ran_is_claimed(root, bash):
    _write(root, "echo 2\n")
    bash("tests/run.sh", duration_ms=60_000)
    _commit(root, bash)

    assert _outcome(root) == ("claimed", ["tools"])


def test_a_backdated_file_is_not_taken_for_a_checked_one(root, bash):
    _write(root, "echo 2\n")
    bash("tests/run.sh")
    _write(root, "echo 3\n")
    os.utime(root / "tools" / "a.sh", (1, 1))
    _commit(root, bash)

    assert _outcome(root) == ("claimed", ["tools"])


def test_a_file_the_commit_deleted_is_claimed(root, bash):
    bash("tests/run.sh")
    (root / "tools" / "a.sh").unlink()
    _commit(root, bash)

    assert _outcome(root) == ("claimed", ["tools"])


def test_a_check_with_no_known_duration_covers_nothing_a_commit_reports(root, bash):
    _write(root, "echo 2\n")
    bash("tests/run.sh", duration_ms=None)
    _commit(root, bash)

    assert _outcome(root) == ("claimed", ["tools"])


def test_a_commit_without_any_check_is_claimed(root, bash):
    _write(root, "echo 2\n")
    _commit(root, bash)

    assert _outcome(root) == ("claimed", ["tools"])


def test_a_pass_from_before_the_run_does_not_verify_it(root, bash):
    _write(root, "echo 2\n")
    bash("tests/run.sh")
    executions.finish(root, executions.load(root)[-1].id, outcome="ok")
    executions.start(root, "a second run", session="s1")
    _commit(root, bash)

    assert _outcome(root) == ("claimed", ["tools"])
