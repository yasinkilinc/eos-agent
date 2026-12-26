"""Named constants and what they are worth (2.15.0).

A codebase that names its strings hides them from a reader: the file that uses
`Constants.CARD_CHAR` says nothing about "cardCategory". The index holds both,
and `eos trace` gives the values the traced file and its direct dependencies name.
"""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from core.plugins.java.plugin import JavaPlugin
from core.plugins.javascript.plugin import TypeScriptPlugin
from core.plugins.python.plugin import PythonPlugin

REPO = Path(__file__).resolve().parents[1]

CONSTANTS = '''package p;
public final class Constants {
    public static final String CARD_CHAR = "cardCategory";
    static final int MAX_TRIES = 3;
    public static final String ALIAS = Other.CARD_CHAR;
    private static final Logger log = LoggerFactory.getLogger(Constants.class);
    private final String NOT_STATIC = "x";
    // public static final String GONE = "gone";
    public static final String JOINED = "a;b" + "c";
}
'''
RESOLVER = '''package p;
import static p.Constants.CARD_CHAR;
public class Resolver {
    private static final String OWN_CHAR = "own";
    private Constants constants;
    String find() {
        return get(CARD_CHAR) + get(OWN_CHAR) + get(Constants.MAX_TRIES) + "CARD_IN_TEXT";
    }
    String get(Object key) { return null; }
}
'''
COMMAND = '''package p;
public class Command {
    private final Resolver resolver;
    void run() { resolver.find(); }
}
'''


def _values(plugin, path, text):
    return {c.name: c.value for c in plugin.parse_file(path, text).constants}


def test_java_constants_carry_their_value_as_written():
    parsed = JavaPlugin().parse_file("Constants.java", CONSTANTS)
    assert {c.name: c.value for c in parsed.constants} == {
        "CARD_CHAR": '"cardCategory"', "MAX_TRIES": "3", "ALIAS": "Other.CARD_CHAR", "JOINED": '"a;b" + "c"'}
    card = parsed.constants[0]
    assert (card.owner, card.line) == ("Constants", 3)


def test_an_interface_field_is_a_constant_without_modifiers():
    assert _values(JavaPlugin(), "K.java", 'interface K { String A_KEY = "a"; }') == {"A_KEY": '"a"'}


def test_a_local_variable_is_not_a_constant():
    assert _values(JavaPlugin(), "K.java", 'class K { void f() { final String A_KEY = "a"; } }') == {}


def test_java_names_the_constants_it_uses_once_and_not_from_text():
    uses = JavaPlugin().parse_file("Resolver.java", RESOLVER).constant_uses
    assert "CARD_CHAR" in uses and "OWN_CHAR" in uses and "Constants.MAX_TRIES" in uses
    assert "CARD_IN_TEXT" not in uses
    assert len(uses) == len(set(uses))


def test_python_constants_at_module_and_class_level():
    parsed = PythonPlugin().parse_file("k.py", 'A_KEY = "a"\nB_KEY: int = 2\nlower = 1\n'
                                               'class K:\n    C_KEY = (1, 2)\n    def f(self):\n        D_KEY = 1\n'
                                               '        return A_KEY, K.C_KEY\n')
    assert [(c.name, c.value, c.owner, c.line) for c in parsed.constants] == [
        ("A_KEY", '"a"', None, 1), ("B_KEY", "2", None, 2), ("C_KEY", "(1, 2)", "K", 5)]
    assert {"A_KEY", "K.C_KEY"} <= set(parsed.constant_uses)


def test_typescript_constants_at_top_level():
    found = _values(TypeScriptPlugin(), "k.ts", "export const A_KEY = 'a';\nconst B_KEY: number = 2\n"
                                                "const camel = 1;\nfunction f() {\n  const C_KEY = 3;\n}\n")
    assert found == {"A_KEY": "'a'", "B_KEY": "2"}


def test_a_long_value_is_cut_and_a_credential_is_withheld():
    parsed = _values(PythonPlugin(), "k.py", f'LONG_TEXT = "{"x" * 500}"\nAPI_TOKEN = "Zm9vYmFyOmJhejEyMzQ1"\n')
    assert len(parsed["LONG_TEXT"]) <= 200 and parsed["LONG_TEXT"].endswith("…")
    assert parsed["API_TOKEN"] is None


def _scanned(tmp_path: Path, files=None) -> Path:
    proj = tmp_path / "proj"
    src = proj / "src/main/java/p"
    src.mkdir(parents=True)
    (proj / "pom.xml").write_text("<project/>")
    for name, text in (files or {"Constants": CONSTANTS, "Resolver": RESOLVER, "Command": COMMAND}).items():
        (src / f"{name}.java").write_text(text, encoding="utf-8")
    for args in (["init", str(proj), "--no-ai"], ["scan", str(proj), "--full"], ["index", str(proj)]):
        done = subprocess.run([sys.executable, str(REPO / "core" / "eos.py"), *args], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
    return proj


def _trace(proj, name, *extra):
    done = subprocess.run([sys.executable, str(REPO / "core" / "eos.py"), "trace", str(proj),
                           f"src/main/java/p/{name}.java", *extra], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_index_answers_a_constant_by_name_and_by_value(tmp_path):
    db = sqlite3.connect(_scanned(tmp_path) / ".eos" / "data" / "eos.db")
    assert db.execute("SELECT c.value, c.owner, n.path, c.line FROM constant c JOIN node n USING (nid) "
                      "WHERE c.name = 'CARD_CHAR'").fetchall() == [
        ('"cardCategory"', "Constants", "src/main/java/p/Constants.java", 3)]
    assert db.execute("SELECT name FROM constant WHERE value = '\"cardCategory\"'").fetchall() == [("CARD_CHAR",)]


def test_an_incremental_scan_keeps_the_constants(tmp_path):
    proj = _scanned(tmp_path)
    for args in (["scan", str(proj)], ["index", str(proj)]):
        assert subprocess.run([sys.executable, str(REPO / "core" / "eos.py"), *args],
                              capture_output=True).returncode == 0
    db = sqlite3.connect(proj / ".eos" / "data" / "eos.db")
    assert db.execute("SELECT count(*) FROM constant WHERE name = 'CARD_CHAR'").fetchone() == (1,)


def test_trace_gives_the_values_one_hop_from_the_entry_point(tmp_path):
    text = _trace(_scanned(tmp_path), "Command")
    assert '    src/main/java/p/Constants.java\n      3  CARD_CHAR = "cardCategory"\n' in text
    assert text.count("src/main/java/p/Constants.java\n      ") == 1
    assert 'OWN_CHAR = "own"' in text and "MAX_TRIES = 3" in text


def test_trace_takes_the_owner_named_and_the_files_own_constant_first(tmp_path):
    proj = _scanned(tmp_path, {
        "A": 'package p; class A { static final String THE_KEY = "a"; }',
        "B": 'package p; class B { static final String THE_KEY = "b"; }',
        "UsesB": 'package p; class UsesB { A a; Object f() { return B.THE_KEY; } }',
        "Own": 'package p; class Own { A a; static final String THE_KEY = "own"; Object f() { return THE_KEY; } }',
    })
    named = json.loads(_trace(proj, "UsesB", "--format", "json"))["constants"]
    assert [c["value"] for c in named if c["used_by"].endswith("UsesB.java")] == ['"b"']
    own = json.loads(_trace(proj, "Own", "--format", "json"))["constants"]
    assert [c["value"] for c in own if c["used_by"].endswith("Own.java")] == ['"own"']


def test_an_unqualified_name_in_a_file_that_cannot_see_its_constant_is_left_out(tmp_path):
    proj = _scanned(tmp_path, {
        "A": 'package p; class A { static final String THE_KEY = "a"; }',
        "Enumed": 'package p; class Enumed { Object f(Object x) { return get(THE_KEY); } Object get(Object o) { return o; } }',
    })
    assert json.loads(_trace(proj, "Enumed", "--format", "json"))["constants"] == []
