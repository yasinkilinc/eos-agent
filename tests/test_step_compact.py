import re
import time

import pytest

from core import step_compact as sc

BASE = dict(
    tokens=120_000,
    step_done=True,
    message="Done.",
    background=False,
    plan_mode=False,
    attended=True,
    last_request=None,
    soft=100_000,
    hard=150_000,
)


@pytest.mark.parametrize(
    "change, expected",
    [
        ({}, "step"),
        ({"tokens": 100_000}, ""),
        ({"step_done": False}, ""),
        ({"step_done": False, "tokens": 150_001}, "size"),
        ({"tokens": None}, ""),
        ({"message": "Shall I push it?"}, "question"),
        ({"background": True}, "background"),
        ({"background": True, "tokens": 160_000}, "background"),
        ({"plan_mode": True}, "plan"),
        ({"attended": False}, "unattended"),
        ({"last_request": 95_000}, "retry"),
        ({"last_request": 90_000}, "step"),
        ({"watching": True}, "background"),
        ({"watching": True, "tokens": 150_000}, "background"),
        ({"watching": True, "tokens": 150_001}, "step"),
        ({"watching": True, "tokens": 150_001, "step_done": False}, "size"),
        ({"watching": True, "tokens": 160_000, "hard": 0}, "background"),
        ({"watching": True, "tokens": 160_000, "message": "Ok?"}, "question"),
        # no threshold passed: nothing was refused
        ({"tokens": 90_000, "background": True}, ""),
        ({"step_done": False, "message": "Shall I push it?"}, ""),
        ({"soft": 0, "tokens": 149_000}, ""),
        ({"soft": 0, "tokens": 160_000}, "size"),
        ({"soft": 0, "hard": 0, "tokens": 900_000}, ""),
    ],
)
def test_decide(change, expected):
    assert sc.decide(**{**BASE, **change}) == expected


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Done.\n\n**Shall I push it?**", True),
        ("Which one?\n- a\n- b", True),
        ("Which one?\n\n- a\n- b", True),
        ("Which one?\n\n1. a\n2. b", True),
        ("Which one?\n\n- a\n\n- b", True),
        ("Which one?\n\n- a\n\n  more about a", True),
        ("Which one?\n\n1. a\n\n   more about a\n\n2. b", True),
        ("Why did it fail? The id was missing.\n\nFixed and pushed.", False),
        ("See https://x.example/a?b=1", False),
        ("Did you open https://x.example/a?", True),
        ("Which one?\n\n| Way | Cost |\n|---|---:|\n| a | 1 |\n| b | 2 |", True),
        ("Which one?\n| Way | Cost |\n|---|---:|\n| a | 1 |", True),
        ("Which one?\n\nWay | Cost\n---|---\na | 1", True),
        ("Shall I apply this?\n\n```diff\n- a\n+ b\n```", True),
        ("Shall I apply this?\n\n```diff\n- a\n\n+ b\n```", True),
        ("Shall I apply this?\n\n~~~~\n~~~\n\nb\n~~~~", True),
        ("Which one?\n\n- a\n\n```sh\nmake a\n```\n\n- b", True),
        ("要推送吗？", True),
        ("هل أدفع؟", True),
        ("要打开 https://x.example/a？", True),
        ("Pushed.\n\n```js\nconst a = b ? 1 : 2\n```", False),
        ("Pushed.\n\n| Check | Result |\n|---|---|\n| Clean? | yes |", False),
        ("Which one?\n\n| Way |\n|---|\n| a |\n\nI took a and pushed.", False),
        ("```\nmake\n```\n\nDone.\n\n```\n\nShall I push it?", True),
        ("", False),
    ],
)
def test_asks_user(message, expected):
    assert sc.asks_user(message) is expected


@pytest.mark.parametrize(
    "message",
    [
        "```a\n" * 13_108,
        "```\n\n" * 13_108,
        "`" * 65_536 + "x`",
        "|-|\n" * 16_384,
        "a|\n|-\nb\n" * 7_282,
        "- a\n\n" * 13_108,
        "https://" * 8_192 + "?" * 8_192,
    ],
    ids=["openers", "fences", "backticks", "rows", "tables", "items", "urls"],
)
def test_asks_user_stays_fast_on_a_long_message(message):
    started = time.perf_counter()
    sc.asks_user(message)
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize(
    "command, expected",
    [
        ("git commit -m x", True),
        ("git -C /r push origin main", True),
        ("cd x && git add . && git commit -m y", True),
        ('git -c user.name="A B" commit -m x', True),
        ("eos run finish . x-1 --outcome ok", True),
        ("python3 core/eos.py run finish . x-1 --outcome ok", True),
        ("git log --grep commit", False),
        ('grep "git push" notes.txt', False),
        ("echo ok", False),
        ("tools/ship.sh now", True),
        ("if true; then git push; fi", True),
        ("for r in a b; do git push; done", True),
        ("if x; then :; else git push; fi", True),
        ("{ git push; }", True),
        ("time git push", True),
        ("! git push", True),
        ('GIT_AUTHOR_DATE="2026-01-01 10:00" git commit -m x', True),
        ("GIT_COMMITTER_DATE=$(date) git commit -m x", True),
        ("git \\\n  push origin main", True),
        ("python3 -B core/eos.py run finish . x", True),
        ("/usr/bin/python3 core/eos.py run finish . x", True),
        ("git\npush", False),
        ("echo then git push", False),
        ("(git push)", True),
        ("git -C $(pwd) push", True),
        ('git -c user.name="A B" commit', True),
        ('git -C "$d" commit', True),
        ("git -C ${d} push", True),
        ("N=$((n+1)) git commit -m x", True),
    ],
)
def test_is_step(command, expected):
    assert sc.is_step(command, [r"\bship\.sh\b"]) is expected


def test_a_broken_extra_pattern_is_ignored():
    assert sc.is_step("git push", ["("]) is True
    assert sc.is_step("tools/ship.sh", ["(", r"ship\.sh"]) is True


@pytest.mark.parametrize(
    ("pattern", "error"),
    [("a{99999999999}", OverflowError), ("(" * 5000 + ")" * 5000, RecursionError)],
)
def test_an_extra_pattern_past_pythons_limits_is_ignored(pattern, error):
    with pytest.raises(error):
        re.compile(pattern)
    assert sc.is_step("tools/ship.sh", [pattern, r"ship\.sh"]) is True
    assert sc.is_step("make all", [pattern]) is False


@pytest.mark.parametrize(
    "command",
    [
        "\n" * 32_768,
        "    \n" * 6_554,
        "||||" * 8_192,
        "f(a);f(a);" * 3_277,
        "git " + "-C " * 10_922 + "x",
        "git " + "--git-dir " * 3_277 + "x",
        "(git -x" * 4_681,
        "(git -C x" * 3_641,
    ],
    ids=[
        "blank",
        "indented",
        "pipes",
        "calls",
        "dash-C",
        "git-dir",
        "parens",
        "parens-C",
    ],
)
def test_is_step_stays_fast_on_a_long_command(command):
    started = time.perf_counter()
    assert sc.is_step(command, []) is False
    assert time.perf_counter() - started < 1.0
