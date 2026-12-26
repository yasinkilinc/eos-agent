"""Python plugin for EOS.

Uses only stdlib `ast` for parsing. No third-party dependencies.
"""
import ast
import re
from pathlib import Path
from typing import List

from ..base import LanguagePlugin
from .. import constants
from ...knowledge.semantic import Constant, Export, FileSemantic, Import, Symbol


class PythonPlugin(LanguagePlugin):
    name = "python"
    extensions = (".py",)

    def detect(self, root: Path) -> bool:
        # Marker-based detection; .py files are caught by the extension walk
        # in PluginRegistry.detect_languages.
        return any((root / m).exists() for m in ("pyproject.toml", "setup.py", "requirements.txt", "Pipfile"))

    def parse_file(self, rel_path: str, content: str) -> FileSemantic:
        file_sem = FileSemantic(path=rel_path, language=self.name)
        try:
            tree = ast.parse(content, filename=rel_path)
        except SyntaxError:
            return file_sem

        # Module docstring
        file_sem.doc = ast.get_docstring(tree)

        # Imports
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    file_sem.imports.append(
                        Import(
                            module=alias.name,
                            name=alias.name,
                            alias=alias.asname,
                            line=node.lineno,
                        )
                    )
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                for alias in node.names:
                    file_sem.imports.append(
                        Import(
                            module=module,
                            name=alias.name,
                            is_relative=node.level > 0,
                            level=node.level,
                            alias=alias.asname,
                            line=node.lineno,
                        )
                    )

        self._read_constants(file_sem, tree, content)

        # Top-level definitions
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                file_sem.exports.append(
                    Export(name=node.name, kind="function", line=node.lineno, doc=ast.get_docstring(node))
                )
                file_sem.symbols.append(
                    Symbol(name=node.name, kind="function", line=node.lineno, doc=ast.get_docstring(node))
                )
            elif isinstance(node, ast.ClassDef):
                file_sem.exports.append(
                    Export(name=node.name, kind="class", line=node.lineno, doc=ast.get_docstring(node))
                )
                file_sem.symbols.append(
                    Symbol(name=node.name, kind="class", line=node.lineno, doc=ast.get_docstring(node))
                )
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        kind = "method"
                        file_sem.symbols.append(
                            Symbol(
                                name=f"{node.name}.{child.name}",
                                kind=kind,
                                line=child.lineno,
                                doc=ast.get_docstring(child),
                                parent=node.name,
                            )
                        )
            elif isinstance(node, ast.AsyncFunctionDef):
                file_sem.exports.append(
                    Export(name=node.name, kind="function", line=node.lineno, doc=ast.get_docstring(node))
                )
                file_sem.symbols.append(
                    Symbol(name=node.name, kind="function", line=node.lineno, doc=ast.get_docstring(node))
                )

        return file_sem

    @staticmethod
    def _read_constants(file_sem: FileSemantic, tree: ast.Module, content: str) -> None:
        """Names in capitals bound at module or class level, and the ones the file reads."""
        lines = [line.encode("utf-8") for line in content.split("\n")]

        def written(node: ast.expr) -> str:
            first, last = node.lineno - 1, node.end_lineno - 1
            if first == last:
                return lines[first][node.col_offset:node.end_col_offset].decode("utf-8", "replace")
            return b"\n".join([lines[first][node.col_offset:], *lines[first + 1:last],
                               lines[last][:node.end_col_offset]]).decode("utf-8", "replace")

        for owner, body in [(None, tree.body), *((n.name, n.body) for n in tree.body if isinstance(n, ast.ClassDef))]:
            for node in body:
                targets = node.targets if isinstance(node, ast.Assign) else (
                    [node.target] if isinstance(node, ast.AnnAssign) and node.value else [])
                for target in targets:
                    if isinstance(target, ast.Name) and constants.NAME.fullmatch(target.id):
                        file_sem.constants.append(Constant(
                            name=target.id, value=constants.value(target.id, written(node.value)),
                            owner=owner, line=node.lineno))
        uses = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and constants.NAME.fullmatch(node.id):
                uses[node.id] = None
            elif isinstance(node, ast.Attribute) and constants.NAME.fullmatch(node.attr):
                front = node.value
                name = front.id if isinstance(front, ast.Name) else front.attr if isinstance(front, ast.Attribute) else ""
                uses[f"{name}.{node.attr}" if name else node.attr] = None
        file_sem.constant_uses = list(uses)
