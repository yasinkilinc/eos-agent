"""A project inside a project has its own index; the outer one stops there."""
from pathlib import Path

import pytest

from core import inspector
from core.eos import main
from core.knowledge.builder import KnowledgeBuilder
from core.lib.cache_store import CacheStore
from core.lib.nested import is_instance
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


def test_impact_on_a_nested_file_names_its_project(tmp_path):
    outer = _tree(tmp_path)
    with pytest.raises(ValueError) as refused:
        inspector.impact(outer, "ui/inner/app.ts")
    assert str(refused.value) == ("ui/inner/app.ts belongs to the nested project ui/inner; "
                                  f"run: eos impact {outer}/ui/inner app.ts")


def test_the_pointer_is_short_from_the_project_itself(tmp_path, monkeypatch):
    monkeypatch.chdir(_tree(tmp_path))
    with pytest.raises(ValueError, match=r"run: eos impact ui/inner app\.ts$"):
        inspector.impact(".", "ui/inner/app.ts")


def test_an_unknown_file_outside_a_nested_project_keeps_its_error(tmp_path):
    outer = _tree(tmp_path)
    main(["scan", str(outer)])
    for path in ("ui/none.ts", "../elsewhere.ts", str(tmp_path / "x.ts")):
        with pytest.raises(ValueError, match="No graph node found"):
            inspector.impact(outer, path)


def test_impact_on_a_nested_file_of_a_scanned_project(tmp_path):
    outer = _tree(tmp_path)
    main(["scan", str(outer)])
    with pytest.raises(ValueError, match=r"outer/ui/inner app\.ts$"):
        inspector.impact(outer, "./ui/inner/app.ts")


def test_impact_names_the_innermost_project(tmp_path):
    outer = _tree(tmp_path)
    deep = _project(outer / "ui" / "inner" / "pkg")
    (deep / "b.ts").write_text("export const b = 1;\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"outer/ui/inner/pkg b\.ts$"):
        inspector.impact(outer, "ui/inner/pkg/b.ts")


def test_impact_answers_for_an_included_nested_file(tmp_path):
    outer = _tree(tmp_path, '[scan]\nnested = "include"\n')
    main(["scan", str(outer)])
    assert inspector.impact(outer, "ui/inner/app.ts")["file"] == "ui/inner/app.ts"


def test_the_impact_command_prints_the_pointer(tmp_path, capsys):
    assert main(["impact", str(_tree(tmp_path)), "ui/inner/app.ts"]) == 1
    assert capsys.readouterr().err.startswith("error: ui/inner/app.ts belongs to the nested project ui/inner; ")


def test_a_directory_that_cannot_be_read_is_not_a_project(tmp_path, monkeypatch):
    def refuse(self):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "is_file", refuse)
    assert is_instance(tmp_path) is False


def _cached(outer: Path) -> str:
    return (outer / ".eos" / "data" / "cache" / "file_cache.json").read_text(encoding="utf-8")


def test_a_project_whose_code_is_all_nested_reports_it_and_empties_the_cache(tmp_path):
    outer = _tree(tmp_path)
    (outer / "main.py").unlink()
    marker = outer / "ui" / "inner" / ".eos" / "id.txt"
    marker.unlink()
    _scan(outer)
    assert "ui/inner/app.ts" in _cached(outer)
    marker.write_text("id-inner", encoding="utf-8")
    project = _scan(outer, full=False)
    assert project.files == []
    assert project.report.nested_projects == ["ui/inner"]
    assert "ui/inner/app.ts" not in _cached(outer)


def test_a_full_scan_also_drops_nested_files_from_the_cache(tmp_path):
    outer = _tree(tmp_path)
    marker = outer / "ui" / "inner" / ".eos" / "id.txt"
    marker.unlink()
    _scan(outer)
    marker.write_text("id-inner", encoding="utf-8")
    _scan(outer, full=True)
    assert "ui/inner/app.ts" not in _cached(outer)


@pytest.mark.parametrize("config, expected", [("", False), ('[scan]\nnested = "include"\n', True)])
def test_a_nested_manifest_counts_only_when_included(tmp_path, config, expected):
    outer = _project(tmp_path / "outer", config)
    (outer / "main.py").write_text("x = 1\n", encoding="utf-8")
    inner = _project(outer / "ui")
    (inner / "package.json").write_text('{"dependencies": {"react": "19"}}', encoding="utf-8")
    graph = KnowledgeBuilder().build(_scan(outer), root=outer)
    assert ("react" in graph.tech_stack) is expected


def test_a_project_nested_in_a_linked_parent_is_named_under_the_parent(tmp_path):
    outer = _project(tmp_path / "outer")
    (outer / "main.py").write_text("x = 1\n", encoding="utf-8")
    parent = tmp_path / "upstream"
    _project(parent / "lib")
    (parent / "base.py").write_text("y = 1\n", encoding="utf-8")
    scanner = Scanner(outer, CacheStore(outer / ".eos" / "data" / "cache"))
    project = scanner.scan_with_links({"parent": parent})
    assert project.report.nested_projects == ["@parent:parent/lib"]
