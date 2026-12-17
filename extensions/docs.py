"""Authored Markdown documents: requirements, design records, rules.

A project that writes such documents as Markdown files names their folders in
`.eos/config.toml`:

    [index]
    extensions = ["<eos>/extensions/docs.py"]

    [docs]
    roots = ["requirements/*", "design"]

Every `*.md` below a root is indexed: its title (front matter `title`, else the
first `# ` heading, else the file name), its `status` and the tickets its
`jira` front matter names, read with the project's `[index] ticket_pattern`.
The body goes into full-text search. The files stay the only copy; nothing is
written to the notes.

`brief_lines` lists the documents of the task's tickets in `eos brief`, read
from the files themselves so the brief is current without an index rebuild.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

from core import index
from core.lib.config_io import ConfigIO

SCHEMA = """
CREATE TABLE doc (
    path TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT,
    sha256 TEXT NOT NULL
);
CREATE TABLE doc_ticket (
    path TEXT NOT NULL REFERENCES doc(path),
    ticket TEXT NOT NULL,
    PRIMARY KEY (path, ticket)
) WITHOUT ROWID;
"""

COUNTS = {
    "docs": "SELECT COUNT(*) FROM doc",
}

QUESTIONS = {
    "docs-for": {
        "help": "The documents whose `jira` front matter names a ticket, deprecated last. Takes a ticket key.",
        "sql": """
            SELECT COALESCE(d.status, '-') AS status, d.title, d.path
              FROM doc d
              JOIN doc_ticket t ON t.path = d.path
             WHERE t.ticket = ?
             ORDER BY LOWER(COALESCE(d.status, '')) = 'deprecated', d.path
        """,
    },
}

_KEYS = frozenset({"roots"})
_TICKETS_KEY = re.compile(r"^jira\s*:(.*)$")


@dataclasses.dataclass(frozen=True)
class Document:
    path: str
    title: str
    status: str | None
    tickets: tuple[str, ...]
    body: str
    unclosed: bool = False


def roots(root: Path) -> list[str]:
    """The `[docs] roots` globs; empty when the section or the key is absent."""
    config = root / ".eos" / "config.toml"
    section = ConfigIO.read_toml(config).get("docs", {}) if config.is_file() else {}
    unknown = sorted(set(section) - _KEYS)
    if unknown:
        raise ValueError(f"[docs] in {config}: unknown key(s) {', '.join(unknown)}")
    value = section.get("roots", [])
    if not isinstance(value, list) or not all(
        isinstance(entry, str) for entry in value
    ):
        raise ValueError(f"[docs] roots in {config} must be a list of globs")
    return value


def _matches(root: Path, pattern: str) -> list[Path]:
    found = []
    for match in root.glob(pattern):
        if match.is_dir():
            found.extend(path for path in match.rglob("*.md") if path.is_file())
        elif match.suffix == ".md" and match.is_file():
            found.append(match)
    return found


def documents(root: Path) -> list[Path]:
    """Every `*.md` file under the configured roots, sorted and unique."""
    return sorted({path for pattern in roots(root) for path in _matches(root, pattern)})


def _split(text: str) -> tuple[str, str]:
    """The raw front-matter block and the body after it."""
    if not text.startswith("---\n"):
        return "", text
    front, separator, body = text[4:].partition("\n---\n")
    return (front, body) if separator else ("", text)


def _tickets(front: str, pattern: re.Pattern) -> tuple[str, ...]:
    """Tickets in the `jira` value: a flow list, a scalar, or a block list below the key."""
    lines = front.splitlines()
    for position, line in enumerate(lines):
        match = _TICKETS_KEY.match(line)
        if not match:
            continue
        value = [match.group(1)]
        for following in lines[position + 1 :]:
            # A block list, indented or not (`- KEY` right under the key is valid YAML).
            if not (following[:1].isspace() or following.startswith("-")):
                break
            value.append(following)
        return tuple(dict.fromkeys(pattern.findall("\n".join(value))))
    return ()


def read_document(
    root: Path, path: Path, pattern: re.Pattern | None = None
) -> Document:
    # utf-8-sig: a byte order mark (Windows editors) would hide the front matter.
    text = path.read_text(encoding="utf-8-sig")
    front, body = _split(text)
    fields = index._front_matter(text)
    title = _unquote(fields.get("title")) or index._heading(body) or path.stem
    return Document(
        path=path.relative_to(root).as_posix(),
        title=title,
        status=_unquote(fields.get("status")),
        tickets=_tickets(front, pattern or index._ticket_pattern(root)),
        body=body,
        unclosed=text.startswith("---\n") and not front,
    )


def _unquote(value: str | None) -> str | None:
    """A YAML scalar without its matching quotes; a title holding `: ` has to be quoted."""
    if value and len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value or None


DOCS_LIMIT = 8


def brief_lines(root: Path, task: str, keys: list[str]) -> list[str]:
    """The documents written for a ticket of the task, deprecated last, at most DOCS_LIMIT."""
    if not keys:
        return []
    wanted = set(keys)
    pattern = index._ticket_pattern(root)
    matched = []
    for path in documents(root):
        try:
            document = read_document(root, path, pattern)
        except (OSError, UnicodeDecodeError):
            continue
        if wanted & set(document.tickets):
            matched.append(document)
    if not matched:
        return []
    matched.sort(key=lambda d: ((d.status or "").lower() == "deprecated", d.path))
    named = [key for key in keys if any(key in d.tickets for d in matched)]
    lines = [
        f"DOCUMENTS ({len(matched)}) — written for {', '.join(named)}; read these first"
    ]
    lines += [f"  {d.status or '-'}  {d.title}  {d.path}" for d in matched[:DOCS_LIMIT]]
    if len(matched) > DOCS_LIMIT:
        lines.append(
            f"  …{len(matched) - DOCS_LIMIT} more: eos ask . docs-for {named[0]}"
        )
    return lines


def sources(root: Path, notes_dir: Path):
    yield ("docs-roots", ";".join(roots(root)))
    for path in documents(root):
        yield ("doc", path.relative_to(root).as_posix(), str(path.stat().st_mtime_ns))


def load(build) -> None:
    root = build.root
    configured = roots(root)
    if not configured:
        build.issue(
            "docs",
            str(root / ".eos" / "config.toml"),
            "docs extension configured without [docs] roots; nothing indexed",
        )
        return
    for pattern in configured:
        if not _matches(root, pattern):
            build.issue("docs", pattern, "root matches no Markdown file")
    ticket_pattern = index._ticket_pattern(root)
    for path in documents(root):
        try:
            _, digest = build.read(path)
            document = read_document(root, path, ticket_pattern)
        except (OSError, UnicodeDecodeError) as exc:
            build.issue("docs", str(path), f"unreadable ({exc})")
            continue
        if document.unclosed:
            build.issue(
                "docs",
                str(path),
                "front matter not closed; no title, status or tickets read from it",
            )
        build.conn.execute(
            "INSERT INTO doc(path, title, status, sha256) VALUES (?, ?, ?, ?)",
            (document.path, document.title, document.status, digest),
        )
        build.conn.executemany(
            "INSERT INTO doc_ticket(path, ticket) VALUES (?, ?)",
            [(document.path, ticket) for ticket in document.tickets],
        )
        build.search("doc", document.path, document.title, document.body)
