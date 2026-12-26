"""Named constants, read the same way by every language plugin.

A constant is a name in capitals with a value fixed where it is declared. The
value is kept as the source writes it -- `"cardCategory"`, `3`, `Other.NAME` --
so a string and a number stay apart and an alias still says what it points to.
"""
from __future__ import annotations

import re

from core.notes.guards import _find_credential

NAME = re.compile(r"[A-Z][A-Z0-9_]+")
# `Constants.CARD_CHAR` or `CARD_CHAR`; a type parameter (`T`) is one letter.
_USE = re.compile(r"\b(?:([A-Za-z_$][\w$]*)\s*\.\s*)?([A-Z][A-Z0-9_]+)\b")
_MAX_VALUE = 200


def value(name: str, written: str) -> str | None:
    """The value on one line, cut at 200 characters; None when name and value
    together read like a credential, which the index must not copy."""
    text = " ".join(written.split())
    if _find_credential(f"{name} = {text}"):
        return None
    return text if len(text) <= _MAX_VALUE else text[:_MAX_VALUE - 1] + "…"


def uses(text: str, declared_at: frozenset[int] | set[int] = frozenset()) -> list[str]:
    """Each constant `text` names, once, with the name in front of its dot.
    `declared_at`: offsets where a name is declared, which is not a use."""
    found = {}
    for match in _USE.finditer(text):
        if match.start(2) not in declared_at:
            found[f"{match.group(1)}.{match.group(2)}" if match.group(1) else match.group(2)] = None
    return list(found)
