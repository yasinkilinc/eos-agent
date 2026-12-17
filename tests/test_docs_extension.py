"""The docs extension: authored Markdown documents in the index and the brief.

A project that keeps requirements or design records as Markdown files with a
front matter (`jira`, `status`, `title`) names their folders in `[docs] roots`.
The documents become searchable, carry their tickets and status, and stay
files: nothing is copied into the notes.
"""

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from core import index

REPO = Path(__file__).resolve().parents[1]
EOS = [sys.executable, str(REPO / "core" / "eos.py")]
EXTENSION = (REPO / "extensions" / "docs.py").as_posix()

TR = """\
---
id: TR-1
title: Validate bodies
status: implemented
jira: [ABC-1, ABC-2]
---

# Validate request bodies

Every controller validates its request body.
"""

PR = """\
---
status:
jira: ABC-1
---

# Pay later

A customer may pay the first invoice later.
"""

OLD = """\
---
status: deprecated
jira:
  - ABC-1
---

Replaced by TR-1.
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def _config(root: Path, docs: str | None = '[docs]\nroots = ["reqs/*"]\n') -> None:
    _write(
        root / ".eos" / "config.toml",
        "[index]\n"
        f'extensions = ["{EXTENSION}"]\n'
        'ticket_pattern = "\\\\b[A-Z]+-[0-9]+\\\\b"\n\n' + (docs or ""),
    )


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / ".eos").mkdir(parents=True)
    monkeypatch.setenv("EOS_STATE_DIR", str(tmp_path / "state"))
    _config(root)
    _write(root / "reqs" / "a" / "TR-1.md", TR)
    _write(root / "reqs" / "a" / "PR-1.md", PR)
    _write(root / "reqs" / "b" / "old.md", OLD)
    return root


def _rows(db: Path, sql: str, *args) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _run(args):
    return subprocess.run(
        EOS + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=os.environ.copy(),
    )


# --- the index ------------------------------------------------------------------------


def test_documents_are_indexed_with_title_status_and_tickets(project):
    db = index.build(project).path

    assert _rows(db, "SELECT path, title, status FROM doc ORDER BY path") == [
        ("reqs/a/PR-1.md", "Pay later", None),
        ("reqs/a/TR-1.md", "Validate bodies", "implemented"),
        ("reqs/b/old.md", "old", "deprecated"),
    ]
    assert _rows(db, "SELECT path, ticket FROM doc_ticket ORDER BY path, ticket") == [
        ("reqs/a/PR-1.md", "ABC-1"),
        ("reqs/a/TR-1.md", "ABC-1"),
        ("reqs/a/TR-1.md", "ABC-2"),
        ("reqs/b/old.md", "ABC-1"),
    ]
    _, hits = index.search(db, "validate bodies")
    assert ("doc", "reqs/a/TR-1.md") in {(h[0], h[1]) for h in hits}


def test_a_changed_document_makes_the_index_stale(project):
    db = index.build(project).path
    _write(
        project / "reqs" / "a" / "TR-1.md",
        TR.replace("status: implemented", "status: draft"),
    )
    os.utime(project / "reqs" / "a" / "TR-1.md", ns=(1, 1))

    assert index.refresh(project) is not None
    assert _rows(db, "SELECT status FROM doc WHERE path = 'reqs/a/TR-1.md'") == [
        ("draft",)
    ]


def test_an_added_document_makes_the_index_stale(project):
    index.build(project)
    _write(project / "reqs" / "b" / "new.md", "# New\n\nBody.\n")

    assert index.refresh(project) is not None


def test_a_document_without_front_matter_is_searchable_and_has_no_ticket(project):
    _write(project / "reqs" / "b" / "plain.md", "# Plain notes\n\nA wombat appears.\n")
    db = index.build(project).path

    assert _rows(db, "SELECT title FROM doc WHERE path = 'reqs/b/plain.md'") == [
        ("Plain notes",)
    ]
    assert (
        _rows(db, "SELECT ticket FROM doc_ticket WHERE path = 'reqs/b/plain.md'") == []
    )
    _, hits = index.search(db, "wombat")
    assert ("doc", "reqs/b/plain.md") in {(h[0], h[1]) for h in hits}


def test_configured_without_roots_records_a_build_issue(project):
    _config(project, docs=None)
    db = index.build(project).path

    issues = _rows(db, "SELECT problem FROM build_issue WHERE source = 'docs'")
    assert any("[docs] roots" in problem for (problem,) in issues)
    assert _rows(db, "SELECT COUNT(*) FROM doc") == [(0,)]


def test_a_root_matching_nothing_records_a_build_issue(project):
    _config(project, docs='[docs]\nroots = ["reqs/*", "nowhere/*"]\n')
    db = index.build(project).path

    issues = _rows(db, "SELECT ref, problem FROM build_issue WHERE source = 'docs'")
    assert any(ref == "nowhere/*" for ref, _ in issues)
    assert _rows(db, "SELECT COUNT(*) FROM doc") == [(3,)]


def test_an_unknown_docs_key_is_a_build_issue_and_indexes_nothing(project):
    _config(project, docs='[docs]\nroots = ["reqs/*"]\nroot = "reqs"\n')
    db = index.build(project).path

    issues = _rows(
        db, "SELECT ref, problem FROM build_issue WHERE source = 'extension'"
    )
    assert (
        len(issues) == 1
        and issues[0][0] == "docs"
        and "unknown key(s) root" in issues[0][1]
    )
    assert _rows(db, "SELECT COUNT(*) FROM doc") == [(0,)]


def test_docs_for_lists_the_documents_of_a_key_deprecated_last(project):
    index.build(project)

    result = _run(["ask", str(project), "docs-for", "ABC-1", "--format", "json"])

    assert result.returncode == 0, result.stderr
    rows = json.loads(result.stdout)
    assert [row["path"] for row in rows] == [
        "reqs/a/PR-1.md",
        "reqs/a/TR-1.md",
        "reqs/b/old.md",
    ]


def test_a_project_without_the_extension_has_no_doc_table(tmp_path, monkeypatch):
    monkeypatch.setenv("EOS_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "plain"
    (root / ".eos").mkdir(parents=True)
    _write(root / "reqs" / "a" / "TR-1.md", TR)

    db = index.build(root).path

    assert (
        _rows(db, "SELECT name FROM sqlite_master WHERE name IN ('doc', 'doc_ticket')")
        == []
    )


# --- the brief ------------------------------------------------------------------------


def test_the_brief_lists_the_documents_of_the_tasks_ticket(project):
    from core import brief

    text = brief.build(project, task="ABC-1 add pay later")

    assert "DOCUMENTS (3) — written for ABC-1" in text
    assert "  -  Pay later  reqs/a/PR-1.md" in text
    assert "  implemented  Validate bodies  reqs/a/TR-1.md" in text
    assert text.index("reqs/a/TR-1.md") < text.index("deprecated  old  reqs/b/old.md")


def test_the_brief_reads_the_file_not_the_index(project):
    from core import brief

    index.build(project)
    _write(project / "reqs" / "a" / "TR-1.md", TR.replace("title: Validate bodies", "title: Validate request bodies"))

    assert "Validate request bodies" in brief.build(project, task="ABC-2 x")


def test_the_brief_caps_documents_at_eight(project):
    from core import brief

    for n in range(10):
        _write(project / "reqs" / "c" / f"TR-{n:02d}.md", f"---\njira: [ABC-9]\n---\n\n# Copy {n}\n")

    text = brief.build(project, task="ABC-9 validate")

    assert "DOCUMENTS (10)" in text
    assert sum("reqs/c/TR-" in line for line in text.splitlines()) == 8
    assert "  …2 more: eos ask . docs-for ABC-9" in text


def test_the_more_line_is_a_command_that_runs(project):
    for n in range(10):
        _write(
            project / "reqs" / "c" / f"TR-{n:02d}.md",
            f"---\njira: [ABC-9]\n---\n\n# Copy {n}\n",
        )
    from core import brief

    line = next(
        l
        for l in brief.build(project, task="ABC-9 x").splitlines()
        if "more: eos ask" in l
    )
    command = line.split("more: eos ", 1)[1].split()
    command[1] = str(project)

    result = _run(command + ["--format", "json"])

    assert result.returncode == 0, result.stderr
    assert len(json.loads(result.stdout)) == 10


def test_the_brief_header_names_no_workspace_process(project):
    from core import brief

    header = next(
        l
        for l in brief.build(project, task="ABC-1 x").splitlines()
        if l.startswith("DOCUMENTS")
    )

    assert header == "DOCUMENTS (3) — written for ABC-1; read these first"


def test_quoted_title_and_status_are_unquoted(project):
    from core import brief

    _write(
        project / "reqs" / "a" / "aaa.md",
        "---\ntitle: \"Quoted: title\"\nstatus: 'deprecated'\njira: [ABC-1]\n---\n",
    )
    db = index.build(project).path

    assert _rows(db, "SELECT title, status FROM doc WHERE path = 'reqs/a/aaa.md'") == [
        ("Quoted: title", "deprecated")
    ]
    lines = [
        l
        for l in brief.build(project, task="ABC-1 x").splitlines()
        if l.startswith("  ") and "reqs/" in l
    ]
    assert lines[-2:] == [
        "  deprecated  Quoted: title  reqs/a/aaa.md",
        "  deprecated  old  reqs/b/old.md",
    ]


def test_a_file_with_a_byte_order_mark_keeps_its_front_matter(project):
    path = project / "reqs" / "a" / "bom.md"
    path.write_bytes(
        "﻿---\nstatus: draft\njira: [ABC-7]\n---\n\n# Bom\n".encode("utf-8")
    )
    db = index.build(project).path

    assert _rows(db, "SELECT status FROM doc WHERE path = 'reqs/a/bom.md'") == [
        ("draft",)
    ]
    assert _rows(db, "SELECT ticket FROM doc_ticket WHERE path = 'reqs/a/bom.md'") == [
        ("ABC-7",)
    ]


def test_an_unindented_block_list_names_its_tickets(project):
    _write(
        project / "reqs" / "a" / "flat.md",
        "---\njira:\n- ABC-5\n- ABC-6\nstatus: draft\n---\n",
    )
    db = index.build(project).path

    assert _rows(
        db,
        "SELECT ticket FROM doc_ticket WHERE path = 'reqs/a/flat.md' ORDER BY ticket",
    ) == [("ABC-5",), ("ABC-6",)]


def test_an_unclosed_front_matter_is_searchable_and_a_build_issue(project):
    _write(
        project / "reqs" / "a" / "open.md", "---\njira: [ABC-8]\nA platypus waits.\n"
    )
    db = index.build(project).path

    assert (
        _rows(db, "SELECT ticket FROM doc_ticket WHERE path = 'reqs/a/open.md'") == []
    )
    issues = _rows(db, "SELECT ref, problem FROM build_issue WHERE source = 'docs'")
    assert any(
        ref.endswith("open.md") and "front matter not closed" in problem
        for ref, problem in issues
    )
    _, hits = index.search(db, "platypus")
    assert ("doc", "reqs/a/open.md") in {(h[0], h[1]) for h in hits}


def test_no_ticket_or_no_match_means_no_section(project):
    from core import brief

    assert "DOCUMENTS" not in brief.build(project, task="add pay later")
    assert "DOCUMENTS" not in brief.build(project, task="ZZZ-1 add pay later")


def test_without_the_extension_the_brief_has_no_documents_section(tmp_path, monkeypatch):
    from core import brief

    monkeypatch.setenv("EOS_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "plain"
    (root / ".eos").mkdir(parents=True)
    _write(root / "reqs" / "a" / "TR-1.md", TR)

    assert "DOCUMENTS" not in brief.build(root, task="ABC-1 add pay later")
