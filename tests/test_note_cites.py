"""A note goes stale over the lines it cites, not over any byte of the file.

Measured on a real store: 181 stale (note, file) pairs, and in 107 of them no
line holding a name the note cites had changed -- a long script collected one
false mark per note on every unrelated edit, so the true marks went unread.
"""
import subprocess
import sys
from pathlib import Path

import pytest

from core import inject, notes

EOS = [sys.executable, str(Path(__file__).resolve().parents[1] / "core" / "eos.py")]
SCRIPT = "#!/bin/sh\nload_password() {\n  read_secret\n}\nretry_limit=3\nsend_report --quiet\n"
BODY = "`retry_limit` is 3 because send_report answers late."


@pytest.fixture
def root(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    assert subprocess.run(EOS + ["init", str(project), "--no-ai"], capture_output=True).returncode == 0
    (project / "run.sh").write_text(SCRIPT, encoding="utf-8")
    return project


def _add(root: Path, title: str = "The runner gives up early", body: str = BODY, scope=("run.sh",)) -> Path:
    return notes.add_note(root, "finding", title, body, scope=list(scope), tags=["run"])


def _change(root: Path, old: str, new: str) -> None:
    path = root / "run.sh"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def _stale(root: Path) -> list[str]:
    return [item["note"] for item in notes.stale_notes(root)]


def test_a_change_away_from_the_cited_lines_leaves_the_note_current(root):
    _add(root)
    _change(root, "read_secret", "read_secret --cached")
    assert _stale(root) == []


def test_a_change_of_a_cited_line_marks_it(root):
    path = _add(root)
    _change(root, "retry_limit=3", "retry_limit=5")
    assert _stale(root) == [path.name]


def test_a_cited_line_that_goes_marks_it(root):
    path = _add(root)
    _change(root, "retry_limit=3\n", "")
    assert _stale(root) == [path.name]


def test_a_new_line_beside_the_cited_ones_leaves_it_current(root):
    """A new option or a help line names the same things and changes no claim."""
    _add(root)
    (root / "run.sh").write_text(SCRIPT + "echo retry_limit is $retry_limit\n", encoding="utf-8")
    assert _stale(root) == []


def test_why_a_note_was_reaffirmed_is_not_a_citation(root):
    """`--reaffirm` text is about what changed in the file, not what the note claims."""
    path = _add(root)
    _change(root, "read_secret", "read_secret --cached")
    notes.amend_note(path, root, reaffirm="only read_secret got --cached;\nload_password is as it was")
    _change(root, "read_secret --cached", "read_secret --fresh")
    assert _stale(root) == []
    _change(root, "retry_limit=3", "retry_limit=5")
    assert _stale(root) == [path.name]


def test_a_note_citing_much_records_a_bounded_line(root):
    names = [f"option_{n}" for n in range(200)]
    (root / "run.sh").write_text("".join(f"{name}=1\n" for name in names), encoding="utf-8")
    recorded = notes.parse_note(_add(root, body=" ".join(names))).scope_cites
    assert len(recorded[0]) < 300


def test_moved_or_reindented_cited_lines_are_the_same_lines(root):
    _add(root)
    (root / "run.sh").write_text("# new header\n" + SCRIPT.replace("retry_limit=3", "    retry_limit=3"),
                                 encoding="utf-8")
    assert _stale(root) == []


def test_a_note_citing_nothing_in_the_file_is_held_to_the_whole_file(root):
    path = _add(root, body="Run it twice after a release.")
    assert notes.parse_note(path).scope_cites == []
    _change(root, "read_secret", "read_secret --cached")
    assert _stale(root) == [path.name]


def test_the_name_of_the_file_itself_is_not_a_citation(root):
    (root / "run.sh").write_text(SCRIPT + "# usage: run.sh\n", encoding="utf-8")
    assert notes.parse_note(_add(root, body="Start `run.sh` twice after a release.")).scope_cites == []


def test_a_name_on_many_lines_is_no_citation(root):
    (root / "run.sh").write_text("".join(f"log_line {n}\n" for n in range(30)), encoding="utf-8")
    assert notes.parse_note(_add(root, body="Each step calls `log_line` once.")).scope_cites == []


def test_a_note_written_before_cites_is_held_to_the_whole_file(root):
    path = _add(root)
    text = path.read_text(encoding="utf-8")
    start = text.index("scope_cites:")
    path.write_text(text[:start] + text[text.index("\n", text.index("  - ", start)) + 1:], encoding="utf-8")
    assert notes.parse_note(path).scope_cites == []
    _change(root, "read_secret", "read_secret --cached")
    assert _stale(root) == [path.name]


def test_amend_records_the_cited_lines_again(root):
    path = _add(root)
    _change(root, "retry_limit=3", "retry_limit=5")
    notes.amend_note(path, root, body="`retry_limit` is 5 since the last change.")
    assert _stale(root) == []
    _change(root, "read_secret", "read_secret --cached")
    assert _stale(root) == []
    _change(root, "retry_limit=5", "retry_limit=6")
    assert _stale(root) == [path.name]


def test_an_amend_of_metadata_keeps_what_was_recorded(root):
    path = _add(root)
    before = notes.parse_note(path).scope_cites
    _change(root, "retry_limit=3", "retry_limit=5")
    notes.amend_note(path, root, aliases=["early exit"])
    assert notes.parse_note(path).scope_cites == before and _stale(root) == [path.name]


def test_the_injected_note_carries_the_same_verdict(root):
    _add(root)
    target = [("proj", root, str(root), "run.sh", str(root / "run.sh"))]
    _change(root, "read_secret", "read_secret --cached")
    text, _ = inject.context_for(target, set(), pointer="{path} {words}")
    assert "The runner gives up early" in text and "STALE" not in text
    _change(root, "retry_limit=3", "retry_limit=5")
    text, _ = inject.context_for(target, set(), pointer="{path} {words}")
    assert "STALE" in text


# --- recording it for notes that exist already ---------------------------------


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True)


def _strip(path: Path) -> None:
    lines, out, inside = path.read_text(encoding="utf-8").splitlines(keepends=True), [], False
    for line in lines:
        if line.startswith("scope_cites:"):
            inside = True
            continue
        if inside and line.startswith("  - "):
            continue
        inside = False
        out.append(line)
    path.write_text("".join(out), encoding="utf-8")


def _record(root: Path, *flags: str):
    return subprocess.run(EOS + ["note", "record-cites", str(root), *flags], capture_output=True, text=True)


def test_record_cites_reads_the_version_the_note_was_written_against(root):
    _git(root, "init", "-q")
    _git(root, "add", "run.sh")
    _git(root, "commit", "-qm", "one")
    unrelated = _add(root)
    touched = _add(root, title="Secrets come from the reader", body="load_password calls `read_secret` once.")
    for path in (unrelated, touched):
        _strip(path)
    _change(root, "read_secret", "read_secret --cached")
    _git(root, "commit", "-qam", "two")
    assert sorted(_stale(root)) == sorted([unrelated.name, touched.name])

    before = unrelated.read_text(encoding="utf-8")
    listed = _record(root)
    assert listed.returncode == 0 and "2 note(s) would" in listed.stdout, listed.stdout + listed.stderr
    assert unrelated.read_text(encoding="utf-8") == before

    done = _record(root, "--apply")
    assert done.returncode == 0 and "2 note(s)" in done.stdout
    assert _stale(root) == [touched.name]
    after = unrelated.read_text(encoding="utf-8")
    _strip(unrelated)
    assert unrelated.read_text(encoding="utf-8") == before != after
    assert "1 note(s)" in _record(root, "--apply").stdout and unrelated.read_text(encoding="utf-8") == after
    assert "Nothing to record" in _record(root, "--apply").stdout


def test_record_cites_leaves_a_note_whose_version_is_not_in_history(root):
    _git(root, "init", "-q")
    path = _add(root)  # the script was never committed as it was
    _strip(path)
    _change(root, "read_secret", "read_secret --cached")
    _git(root, "add", "run.sh")
    _git(root, "commit", "-qm", "one")
    before = path.read_text(encoding="utf-8")
    done = _record(root, "--apply")
    assert done.returncode == 0 and path.read_text(encoding="utf-8") == before
    assert f"{path.name}: run.sh as the note recorded it is not in git history" in done.stdout
    assert _stale(root) == [path.name]


def test_the_stop_gate_leaves_out_a_worktree_copy_that_still_holds_the_lines(root, tmp_path):
    """The main checkout moved on; the copy this session edited still has them."""
    from core import note_gate

    _add(root)
    _change(root, "retry_limit=3", "retry_limit=5")
    copy = tmp_path / "wt-run.sh"
    copy.write_text(SCRIPT + "echo more\n", encoding="utf-8")
    assert note_gate.stale_handwritten(root, {"run.sh": [str(copy)]}) == []
    copy.write_text(SCRIPT.replace("retry_limit=3", "retry_limit=9"), encoding="utf-8")
    assert len(note_gate.stale_handwritten(root, {"run.sh": [str(copy)]})) == 1
