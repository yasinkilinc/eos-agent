"""Where one project ends and another, inside it, begins.

A directory is a project of its own when `.eos/id.txt` is there: the identity
`eos init` writes and reconcile keys on. A bare `.eos` is not enough -- a notes
directory can live in one, and unrelated tools create one too.
"""
from __future__ import annotations

from pathlib import Path


def is_instance(directory: Path) -> bool:
    return (directory / ".eos" / "id.txt").is_file()
