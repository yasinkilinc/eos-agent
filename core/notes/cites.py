"""What a note cites in a file it is scoped to, and whether those lines are
still there.

A whole-file hash marks every note about a long script on any edit of it.
Measured on a real store (2026-12-22): of 161 stale notes, 119 had every line
holding a name they cite still in the file, and all 14 read by hand still held.
So the note records, per scope entry, a short hash of each such line; the
whole-file hash still decides for a note that cites nothing there.

Three things are deliberately not a change: a line that only moved or was
re-indented, a new line naming the same thing (an option, a help text), and a
line number the note gives (`run.sh:120`). What this cannot see is a change of
behaviour that leaves every cited line as it was.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

# The rule that made the record. One of another rule says nothing to this one,
# so a reader that does not know it falls back to the whole file.
RULE = "v1-"
HASH_CHARS = 6
# A name on more lines than this is vocabulary of the file, not a place in it.
MAX_LINES = 8
# Lines recorded per file, the rarest names' first: the record sits in the front
# matter every reader of the note pays for.
MAX_RECORDED = 40
MAX_BYTES = 8 * 1024 * 1024
MAX_VERSIONS = 1000

_SPAN = re.compile(r"`([^`\n]{3,120})`")
_NAME = re.compile(r"[A-Za-z_][\w./:-]{3,}")
_FLAG = re.compile(r"(?<!\w)--[a-z][\w-]+")
# What `amend --reaffirm` appends: about the change of the file, not the claim.
_REAFFIRMED = re.compile(r"(?m)^\[\d{4}-\d\d-\d\d\] Still holds: .*(?:\n(?!\s*$).+)*")
# snake_case, a path, a dotted or dashed name, camelCase, an acronym: a word
# of code. A plain word counts only when the author put it in backticks.
_CODE = re.compile(r"[_./:-]|[a-z][A-Z]|[A-Z]{2}")


def _cited(text: str) -> set[str]:
    names = (name.strip(".:/-") for name in _NAME.findall(text))
    return ({span.strip() for span in _SPAN.findall(text)} | set(_FLAG.findall(text))
            | {name for name in names if len(name) > 3 and _CODE.search(name)}) - {""}


def _own_path(entry: str) -> str:
    """The entry without its `@project:<name>/` or `@parent:<label>/`, so a
    shared note gives one digest in the workspace and in the project."""
    return entry.partition("/")[2] if entry.startswith("@") else entry


def _hash(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()[:HASH_CHARS]


def _lines(content: bytes) -> set[str]:
    return {line.strip() for line in content.decode("utf-8", "replace").splitlines()}


def digest(title: str, body: str, entry: str, content: bytes | None) -> str | None:
    """The hashes of the lines of `content` holding what the note cites, None
    when it cites nothing there."""
    if content is None or len(content) > MAX_BYTES:
        return None
    path, lines = _own_path(entry), _lines(content)
    places = []
    for name in _cited(f"{title}\n{_REAFFIRMED.sub('', body)}"):
        if name not in path:
            found = sorted(line for line in lines if name in line)
            if 0 < len(found) <= MAX_LINES:
                places.append((len(found), name, found))
    held = list(dict.fromkeys(line for _, _, found in sorted(places) for line in found))[:MAX_RECORDED]
    return RULE + "".join(sorted(map(_hash, held))) if held else None


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except (OSError, ValueError):
        return None


def unchanged(note, entry: str, paths) -> bool:
    """Whether one of `paths` still holds every line the note cites. False when
    the note recorded none (or by another rule): the whole file decides."""
    stored = dict(zip(note.scope, note.scope_cites)).get(entry)
    if not stored or not stored.startswith(RULE):
        return False
    text = stored[len(RULE):]
    wanted = {text[at:at + HASH_CHARS] for at in range(0, len(text), HASH_CHARS)}
    contents = (_read(Path(path)) for path in paths)
    return any(content is not None and wanted <= set(map(_hash, _lines(content))) for content in contents)


def for_scope(title: str, body: str, resolved: list[tuple[str, Path]]) -> list[str | None]:
    """One record per scope entry; empty when the note cites nothing in any of them."""
    found = [digest(title, body, entry, _read(path)) for entry, path in resolved]
    return found if any(found) else []


class _History:
    """The committed versions of one file by sha256, read as far back as asked."""

    def __init__(self, root: Path, path: Path):
        self.root, self.relative = root, path.relative_to(root).as_posix()
        self.known: dict[str, bytes] = {}
        self.commits = iter((self._git("log", f"-n{MAX_VERSIONS}", "--format=%H", "--", self.relative)
                             or b"").decode().split())

    def _git(self, *args: str) -> bytes | None:
        try:
            done = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, timeout=60, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    def find(self, wanted: str) -> bytes | None:
        while wanted not in self.known:
            commit = next(self.commits, None)
            if commit is None:
                return None
            content = self._git("show", f"{commit}:./{self.relative}")
            if content is not None:
                self.known.setdefault(hashlib.sha256(content).hexdigest(), content)
        return self.known[wanted]


def record(project_root: str | Path, *, apply: bool = False) -> tuple[list[str], list[str]]:
    """Record the cited lines of every note that has file hashes and no cites
    (written before 2.12.0): (file names recorded, problems). Each record is
    taken from the version the note's hash names -- the file as it is, or that
    version from git -- so a note whose cited lines changed since stays stale.
    A note with a version nothing holds any more is left as it was."""
    from core.lib import atomic, lock
    from core.notes import store

    project = Path(project_root).expanduser().resolve()
    histories: dict[Path, _History] = {}
    done, problems = [], []
    for note in store.load_notes(project_root):
        if note.scope_cites or not any(note.scope_hashes):
            continue
        cites, missing = [], None
        for entry, stored in zip(note.scope, note.scope_hashes):
            anchor = store._scope_anchor(project, entry) if stored else None
            if anchor is None:
                cites.append(None)
                continue
            root, path = anchor
            content = _read(path)
            if content is None or hashlib.sha256(content).hexdigest() != stored:
                try:
                    if path not in histories:
                        histories[path] = _History(root, path)
                    content = histories[path].find(stored)
                except ValueError:  # outside its root: never hashed by this module
                    content = None
                if content is None:
                    missing = entry
                    break
            cites.append(digest(note.title, note.body, entry, content))
        if missing is not None:
            problems.append(f"{note.path.name}: {missing} as the note recorded it is not in git history")
            continue
        if not any(cites):
            continue
        if apply:
            with lock.locked(note.path):
                raw = note.path.read_text(encoding="utf-8")
                atomic.write_text(note.path, _with_cites(raw, cites))
        done.append(note.path.name)
    return done, problems


def _with_cites(raw: str, cites: list[str | None]) -> str:
    """`raw` with the list added right after `scope_hashes`, every other byte kept."""
    lines = raw.splitlines(keepends=True)
    index = next(i for i, line in enumerate(lines) if line.startswith("scope_hashes:")) + 1
    while lines[index].startswith("  - "):
        index += 1
    block = ["scope_cites:\n", *(f"  - {cite or 'null'}\n" for cite in cites)]
    return "".join(lines[:index] + block + lines[index:])
