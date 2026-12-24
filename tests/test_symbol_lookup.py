"""A symbol lookup reads the symbols, not the whole parse cache (2.12.2).

The answers must stay those of the parse cache: the file beside it is derived,
so a lookup that cannot trust it reads the cache itself.
"""
import json
from pathlib import Path

import pytest

from core import inspector
from core.lib.cache_store import CacheStore


def _symbol(name, line, kind="method", parent=None):
    return {"name": name, "kind": kind, "line": line, "end_line": line + 1, "parent": parent, "doc": None}


FILES = {
    "src/Zeta.java": [_symbol("Zeta", 1, "class"), _symbol("getTotal", 3, parent="Zeta")],
    "app/billing.py": [_symbol("Invoice", 1, "class"), _symbol("Invoice.total", 2, parent="Invoice"),
                       _symbol("İşlemTOTAL", 9, "function")],
    "app/empty.py": [],
    "src/Alpha.java": [_symbol("total_of", 4, "function"), _symbol("other", 8, "function")],
}


def _project(tmp_path: Path, files=FILES) -> Path:
    proj = tmp_path / "proj"
    _save(proj, files)
    return proj


def _save(proj: Path, files) -> None:
    store = CacheStore(proj / ".eos" / "data" / "cache")
    store._data = {
        path: {"mtime": 1.0, "size": 1, "sha256": "x",
               "semantic": {"path": path, "symbols": symbols, "calls": [{"name": "total"}]}}
        for path, symbols in files.items()
    }
    store.save()


def _parse_cache(proj: Path) -> Path:
    return proj / ".eos" / "data" / "cache" / "file_cache.json"


@pytest.fixture
def parse_cache_reads(monkeypatch):
    reads = []
    real = inspector._read_json

    def counting(path, default):
        if path.name == "file_cache.json":
            reads.append(path)
        return real(path, default)

    monkeypatch.setattr(inspector, "_read_json", counting)
    return reads


def test_a_lookup_after_a_scan_does_not_read_the_parse_cache(tmp_path, parse_cache_reads):
    proj = _project(tmp_path)
    assert [m["name"] for m in inspector.find_symbols(proj, "getTotal")] == ["getTotal"]
    assert inspector.get_parent_implementation(proj, "getTotal")["matches"] == []
    assert parse_cache_reads == []


@pytest.mark.parametrize("query", ["total", "TOTAL", "Invoice.total", "işlem", "İşlem", "o", "", "nothing", "%", "_"])
@pytest.mark.parametrize("limit", [1, 2, 100])
def test_the_answer_is_the_parse_cache_answer(tmp_path, query, limit):
    proj = _project(tmp_path)
    fast = inspector.find_symbols(proj, query, max_results=limit)
    (proj / ".eos" / "data" / "cache" / "symbols.db").unlink()
    assert fast == inspector.find_symbols(proj, query, max_results=limit)


def test_a_rescan_replaces_the_symbols(tmp_path, parse_cache_reads):
    proj = _project(tmp_path)
    _save(proj, {"app/new.py": [_symbol("fresh", 1, "function")]})
    assert inspector.find_symbols(proj, "total") == []
    assert [m["path"] for m in inspector.find_symbols(proj, "fresh")] == ["app/new.py"]
    assert parse_cache_reads == []


def test_a_parse_cache_newer_than_the_symbols_is_read_itself(tmp_path):
    """An older engine, or a scan that died in between, writes only the cache."""
    proj = _project(tmp_path)
    path = _parse_cache(proj)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["app/late.py"] = {"semantic": {"symbols": [_symbol("latecomer", 1)]}}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert [m["path"] for m in inspector.find_symbols(proj, "latecomer")] == ["app/late.py"]


def test_an_unreadable_symbols_file_falls_back(tmp_path):
    proj = _project(tmp_path)
    (proj / ".eos" / "data" / "cache" / "symbols.db").write_bytes(b"not a database" * 100)
    assert [m["name"] for m in inspector.find_symbols(proj, "getTotal")] == ["getTotal"]


def test_a_symbols_file_that_cannot_be_written_does_not_fail_the_scan(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".eos" / "data" / "cache" / "symbols.db").mkdir(parents=True)
    _save(proj, FILES)
    assert _parse_cache(proj).is_file()
    assert [m["name"] for m in inspector.find_symbols(proj, "getTotal")] == ["getTotal"]
    assert [p.name for p in _parse_cache(proj).parent.iterdir() if p.name.endswith(".tmp")] == []


def test_a_project_never_scanned_has_no_symbols(tmp_path):
    (tmp_path / ".eos").mkdir()
    assert inspector.find_symbols(tmp_path, "x") == []
