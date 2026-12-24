"""A line two files of the ledger both hold is one line.

Git merges the ledger by union. When one clone rotated it and another only
appended, the merge brings the moved lines back into the live file: measured
on a shared ledger 2026-12-24, 109,319 lines of which 54,229 were distinct.
Every repeated event counted again, and the swollen live file rotated at once,
pushing the oldest file out before its time.
"""
import json

import pytest

from core import executions, priors
from core.lib import atomic


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / ".eos").mkdir(parents=True)
    monkeypatch.setenv("EOS_STATE_DIR", str(tmp_path / "state"))
    return root


def _run(project, events=6):
    run = executions.start(project, "a run in two files", session="s1")
    for n in range(events):
        executions.event(project, run.id, kind="ran", tool=f"tool{n}")
    return run


def _lines(path):
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


def _merged_back(ledger):
    """The live file rotated here, its lines brought back by a union merge."""
    text = ledger.read_text(encoding="utf-8")
    executions.rotated(ledger, 1).write_text(text, encoding="utf-8")


def test_an_event_in_two_files_is_read_once(project):
    run = _run(project)
    ledger = executions.path_for(project)
    _merged_back(ledger)
    record = executions.load_path(ledger)[0]
    assert [e.tool for e in record.events] == [f"tool{n}" for n in range(6)]
    assert [e.ord for e in record.events] == list(range(6))
    assert len(executions.load_path(ledger, only=run.id)[0].events) == 6


def test_the_cached_fold_reads_it_once_too(project):
    _run(project)
    ledger = executions.path_for(project)
    _merged_back(ledger)
    executions.load_path(ledger)
    executions._held.clear()  # the next process: the rotated fold comes from the cache
    assert len(executions.load_path(ledger)[0].events) == 6


def test_a_fold_cached_by_an_older_reader_is_not_used(project, monkeypatch):
    _run(project)
    ledger = executions.path_for(project)
    _merged_back(ledger)
    stamps = executions._stamps([executions.rotated(ledger, i) for i in range(executions.KEEP_ROTATED, 0, -1)])
    new = executions._cache_key(ledger, stamps)
    monkeypatch.setattr(executions, "FOLD_VERSION", executions.FOLD_VERSION - 1)
    assert executions._cache_key(ledger, stamps) != new


def test_two_equal_events_without_an_id_stay_two(project):
    # Written before events had ids: nothing tells a repeat from a second call.
    run = _run(project, events=0)
    ledger = executions.path_for(project)
    line = json.dumps({"type": "event", "execution": run.id, "at": "2026-01-01T00:00:00+00:00",
                       "kind": "ran", "tool": "x"}) + "\n"
    with open(ledger, "a", encoding="utf-8") as handle:
        handle.write(line * 2)
    assert len(executions.load_path(ledger)[0].events) == 2


def test_a_note_read_in_two_files_is_one_read_for_the_priors(project):
    run = _run(project, events=0)
    executions.event(project, run.id, kind="read", tool="eos", ref=priors.NOTE_REF + "a.md")
    ledger = executions.path_for(project)
    _merged_back(ledger)
    assert [r.reads for r in priors._runs_in(ledger)] == [("a.md",)]


def test_a_live_file_full_of_repeats_is_trimmed_instead_of_rotated(project, monkeypatch):
    run = _run(project)
    ledger = executions.path_for(project)
    _merged_back(ledger)
    monkeypatch.setattr(executions, "MAX_LEDGER_BYTES", ledger.stat().st_size - 1)
    executions.event(project, run.id, kind="ran", tool="new")
    assert not executions.rotated(ledger, 2).exists()
    assert len(_lines(ledger)) == 1
    assert [e.tool for e in executions.load_path(ledger)[0].events] == [f"tool{n}" for n in range(6)] + ["new"]


def test_a_rotation_drops_repeats_from_the_older_files_too(project, monkeypatch):
    run = _run(project)
    ledger = executions.path_for(project)
    text = ledger.read_text(encoding="utf-8")
    executions.rotated(ledger, 2).write_text(text, encoding="utf-8")
    executions.rotated(ledger, 1).write_text(text, encoding="utf-8")
    ledger.unlink()
    for n in range(6):
        executions.event(project, run.id, kind="ran", tool=f"later{n}")
    monkeypatch.setattr(executions, "MAX_LEDGER_BYTES", ledger.stat().st_size - 1)
    executions.event(project, run.id, kind="ran", tool="new")
    files = [p for p in [executions.rotated(ledger, i) for i in range(1, 5)] + [ledger] if p.exists()]
    lines = [line for p in files for line in _lines(p)]
    assert len(lines) == len(set(lines)) == 14
    assert len(executions.load_path(ledger)[0].events) == 13


def test_a_ledger_without_repeats_rotates_as_before(project, monkeypatch):
    run = _run(project)
    ledger = executions.path_for(project)
    before = ledger.read_text(encoding="utf-8")
    monkeypatch.setattr(executions, "MAX_LEDGER_BYTES", ledger.stat().st_size - 1)
    executions.event(project, run.id, kind="ran", tool="new")
    assert executions.rotated(ledger, 1).read_text(encoding="utf-8") == before
    assert len(_lines(ledger)) == 1


def test_a_line_appended_without_the_lock_during_the_trim_is_kept(project, monkeypatch):
    # eos-event (shell) appends without the writers' lock (ADR-029).
    run = _run(project)
    ledger = executions.path_for(project)
    _merged_back(ledger)
    monkeypatch.setattr(executions, "MAX_LEDGER_BYTES", ledger.stat().st_size - 1)
    write_text = atomic.write_text

    def shell_appends_first(path, text, *args, **kwargs):
        if path == ledger:
            with open(ledger, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"kind": "event-line"}) + "\n")
        write_text(path, text, *args, **kwargs)

    monkeypatch.setattr(atomic, "write_text", shell_appends_first)
    executions.event(project, run.id, kind="ran", tool="new")
    lines = [json.loads(line) for line in _lines(ledger)]
    assert [line.get("tool") or line["kind"] for line in lines] == ["event-line", "new"]
