"""A project inside a project has its own index; the outer one stops there."""
from pathlib import Path

from core.eos import main
from core.lib.cache_store import CacheStore
from core.scanner import Scanner


def _project(root: Path, config: str = "") -> Path:
    (root / ".eos").mkdir(parents=True)
    (root / ".eos" / "id.txt").write_text("id-" + root.name, encoding="utf-8")
    (root / ".eos" / "config.toml").write_text(config, encoding="utf-8")
    return root


def _scan(root: Path, full: bool = True):
    return Scanner(root, CacheStore(root / ".eos" / "data" / "cache")).scan(full=full)


def _tree(tmp_path: Path, config: str = "") -> Path:
    outer = _project(tmp_path / "outer", config)
    (outer / "main.py").write_text("x = 1\n", encoding="utf-8")
    inner = _project(outer / "ui" / "inner")
    (inner / "app.ts").write_text("export const a = 1;\n", encoding="utf-8")
    return outer


def test_a_nested_project_is_not_indexed_and_is_reported(tmp_path):
    project = _scan(_tree(tmp_path))
    assert [f.path for f in project.files] == ["main.py"]
    assert project.report.nested_projects == ["ui/inner"]
    assert "typescript" not in project.detected_languages


def test_a_nested_projects_language_is_not_the_outer_ones(tmp_path):
    from core.plugins.registry import PluginRegistry

    outer = _tree(tmp_path)
    assert [p.name for p in PluginRegistry.detect_languages(outer)] == ["python"]
    assert "typescript" in [p.name for p in PluginRegistry.detect_languages(outer, include_nested=True)]


def test_nested_include_keeps_one_graph(tmp_path):
    project = _scan(_tree(tmp_path, '[scan]\nnested = "include"\n'))
    assert {f.path for f in project.files} == {"main.py", "ui/inner/app.ts"}
    assert project.report.nested_projects == []


def test_a_bare_eos_directory_is_not_a_boundary(tmp_path):
    outer = _tree(tmp_path)
    (outer / "ui" / "inner" / ".eos" / "id.txt").unlink()
    assert "ui/inner/app.ts" in {f.path for f in _scan(outer).files}


def test_a_project_nested_after_the_first_scan_leaves_the_cache(tmp_path):
    outer = _tree(tmp_path)
    marker = outer / "ui" / "inner" / ".eos" / "id.txt"
    marker.unlink()
    _scan(outer)
    marker.write_text("id-inner", encoding="utf-8")
    assert [f.path for f in _scan(outer, full=False).files] == ["main.py"]
    cache = (outer / ".eos" / "data" / "cache" / "file_cache.json").read_text(encoding="utf-8")
    assert "ui/inner/app.ts" not in cache


def test_the_scan_command_says_what_it_left_out(tmp_path, capsys):
    assert main(["scan", str(_tree(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "Left out 1 nested project(s), each with its own index: ui/inner\n" in out
    assert '[scan] nested = "include"' in out


def test_the_bench_oracle_counts_an_included_nested_project(tmp_path):
    from core import bench

    outer = _tree(tmp_path, '[scan]\nnested = "include"\n')
    (outer / "ui" / "inner" / "app.ts").write_text("export function nestedOnly() {}\n", encoding="utf-8")
    assert "nestedOnly" in {s.name for s in bench._detected_symbols(outer)}
