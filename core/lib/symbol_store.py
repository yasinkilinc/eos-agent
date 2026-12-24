"""The parsers' symbols on their own, for lookups: .eos/data/cache/symbols.db.

file_cache.json also holds every call, import and annotation (15 of 20 MB on
commons-lang), and a lookup used to decode all of it to read the names. This
keeps one row per file with symbols: its case-folded names to search, and its
symbols as JSON to decode only when a name matches.

Derived and disposable. It records the size and mtime of the file_cache.json it
came from; when they differ, or it cannot be read, `candidates` returns None and
the caller reads the cache itself.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

_NAME = "symbols.db"


def _stamp(stat: os.stat_result) -> str:
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def _symbols(entry: Any) -> list[dict]:
    semantic = entry.get("semantic") if isinstance(entry, dict) else None
    found = semantic.get("symbols") if isinstance(semantic, dict) else None
    return [symbol for symbol in found or [] if isinstance(symbol, dict)]


def from_cache(cache: Any) -> Iterator[tuple[str, list[dict]]]:
    """(path, symbols) of every file with symbols, in the cache's order."""
    for path, entry in cache.items() if isinstance(cache, dict) else []:
        found = _symbols(entry)
        if found:
            yield path, found


def write(cache_path: Path, cache: dict[str, Any], stat: os.stat_result) -> None:
    """Store the symbols of `cache`, just written to `cache_path` as `stat` says.

    A failure leaves the previous file, whose stamp no longer matches: lookups
    get slower, the scan does not fail."""
    temp = None
    try:
        handle, temp = tempfile.mkstemp(prefix=f"{_NAME}.", suffix=".tmp", dir=cache_path.parent)
        os.close(handle)
        with closing(sqlite3.connect(temp)) as conn, conn:
            conn.execute("CREATE TABLE source (stamp TEXT NOT NULL)")
            conn.execute("INSERT INTO source VALUES (?)", (_stamp(stat),))
            # `names` before `symbols`: a search reads the one without the other.
            conn.execute("CREATE TABLE file (ord INTEGER PRIMARY KEY, path TEXT NOT NULL, "
                         "names TEXT NOT NULL, symbols TEXT NOT NULL)")
            conn.executemany("INSERT INTO file(path, names, symbols) VALUES (?, ?, ?)", (
                (path, "\n".join(str(symbol.get("name", "")).casefold() for symbol in found),
                 json.dumps(found, ensure_ascii=False, separators=(",", ":")))
                for path, found in from_cache(cache)))
        os.replace(temp, cache_path.parent / _NAME)
    except (OSError, sqlite3.Error):
        if temp:
            Path(temp).unlink(missing_ok=True)


def candidates(cache_path: Path, needle: str) -> list[tuple[str, str]] | None:
    """(path, symbols as JSON) of the files with a name holding the case-folded
    `needle`, in the cache's order; None when the stored symbols are not those
    of the current cache."""
    database = cache_path.parent / _NAME
    try:
        stamp = _stamp(cache_path.stat())
        with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            if conn.execute("SELECT stamp FROM source").fetchone() != (stamp,):
                return None
            return conn.execute(
                "SELECT path, symbols FROM file WHERE instr(names, ?) ORDER BY ord", (needle,)).fetchall()
    except (OSError, sqlite3.Error):
        return None
