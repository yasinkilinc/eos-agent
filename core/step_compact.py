"""Decide whether a finished step is worth a compaction.

A compaction the window forces lands in the middle of a task. One asked for
right after a step (a commit, a push, a closed run) summarises finished work
instead. Pure functions: the hooks in core/hooks.py gather the facts.
"""

import re

# Context growth needed to ask again after a request that led to no compaction.
RETRY_GROWTH = 30_000

# The patterns run on commands of any length: only _START may cross a newline,
# no repeat crosses a separator and each text matches in one way, or the search
# turns quadratic (blank lines) or exponential (`git -C -C ...`).
_GAP = r"[^\S\n]+"
# `$(...)` or `$((...))`; a bare parenthesis starts a command, so no word holds one.
_SUBST = r"\$\(\(?[^()\n]*\)\)?|\$(?!\()"
_VALUE = rf"""(?:"[^"]*"|'[^']*'|{_SUBST}|[^\s;&|()"'$])*"""
# At the start of the command or of a part of a compound one, so that a search
# for "git push" is not a push. Shell words and assignments may come first.
_START = (
    r"(?:^|[\n;&|(])[^\S\n]*" rf"(?:(?:then|do|else|time|!|\{{|\w+={_VALUE}){_GAP})*"
)
_PATH = r"(?:[^\s;&|()]*/)?"
_PYTHON = rf"(?:{_PATH}python[\d.]*{_GAP}(?:-\w+{_GAP})*)?"
_WORD = rf"""(?:"[^"]*"|'[^']*'|{_SUBST}|[^\s"';&|()$])+"""
# Options that take the next word, and every other one.
_TAKES_WORD = r"(?:-[Cc]|--git-dir|--work-tree|--namespace)"
_GIT_OPTION = rf"(?:{_TAKES_WORD}{_GAP}{_WORD}|(?!{_TAKES_WORD}\s)-{_WORD}){_GAP}"
_STEPS = (
    re.compile(rf"{_START}{_PATH}git{_GAP}(?:{_GIT_OPTION})*(?:commit|push)(?![\w-])"),
    re.compile(rf"{_START}{_PYTHON}{_PATH}eos(?:\.py)?{_GAP}run{_GAP}finish(?![\w-])"),
)

_QUESTION_MARKS = "?？؟"  # Latin, full-width, Arabic
# Stops before closing punctuation, so a question mark after a URL survives.
_URL = re.compile(r"https?://[^\s？؟]*[^\s？؟?!.,;:)*_]")
_LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")


def is_step(command: str, extra: list[str]) -> bool:
    """True when the shell command ends a step of work: a commit, a push, a
    closed run, or a match of one of the project's `extra` regexes."""
    joined = command.replace("\\\n", " ")  # line continuations
    if any(pattern.search(joined) for pattern in _STEPS):
        return True
    for source in extra:
        try:
            if re.search(source, command):
                return True
        except (re.error, OverflowError, RecursionError):  # all three from compiling it
            continue
    return False


def _fence(line: str) -> str:
    """The backticks or tildes with which the line opens a fenced block, or ""."""
    text = line.strip()
    run = text[: len(text) - len(text.lstrip(text[:1]))]
    if not run.startswith(("```", "~~~")):
        return ""
    # A backtick later on the line makes it inline code.
    return "" if run[0] == "`" and "`" in text[len(run) :] else run


def _prose(message: str) -> str:
    """The message without its fenced blocks and tables. A fence that is never
    closed hides nothing: the lines after it stay."""
    kept: list[str] = []
    fenced: list[str] = []  # the open block, put back when nothing closes it
    fence, in_table = "", False
    for line in message.split("\n"):
        text = line.strip()
        if fence:
            fenced.append(line)
            if text.startswith(fence) and not text.strip(fence[0]):
                fence, fenced = "", []
            continue
        if in_table and "|" in line:
            continue
        # The row under a table's header: only pipes, dashes, colons and spaces.
        in_table = "|" in text and "-" in text and not text.strip("|-: \t")
        if in_table:
            if kept and "|" in kept[-1]:
                kept.pop()
            continue
        fence = _fence(line)
        (fenced if fence else kept).append(line)
    return "\n".join(kept + fenced)


def asks_user(message: str) -> bool:
    """True when the last paragraph of the message holds a question. A list
    belongs to the paragraph that introduces it, with its indented blocks; code
    blocks and tables are passed over."""
    blocks = re.split(r"\n\s*\n", _prose(message).strip())
    last = len(blocks) - 1
    while last > 0 and (blocks[last][:1].isspace() or _LIST_ITEM.match(blocks[last])):
        last -= 1
    text = _URL.sub("", "\n".join(blocks[last:]))
    return any(mark in text for mark in _QUESTION_MARKS)


def decide(
    *,
    tokens: int | None,
    step_done: bool,
    message: str,
    background: bool,
    plan_mode: bool,
    attended: bool,
    last_request: int | None,
    soft: int,
    hard: int,
    watching: bool = False,
) -> str:
    """Why to compact now, "step" or "size"; past a threshold but refused, the
    word for why: "background", "plan", "unattended", "retry" or "question";
    below every threshold, "".

    `tokens` is the context size, `last_request` its size at the last request no
    compaction followed. A threshold of 0 is off. `background`: work is still
    running; `watching`: only watchers are, which hold nothing past `hard`."""
    if tokens is None:
        return ""
    over_hard = bool(hard) and tokens > hard
    if step_done and soft and tokens > soft:
        why = "step"
    elif over_hard:
        why = "size"
    else:
        return ""
    if background or (watching and not over_hard):
        return "background"
    if plan_mode:
        return "plan"
    if not attended:
        return "unattended"
    if last_request is not None and tokens - last_request < RETRY_GROWTH:
        return "retry"
    if asks_user(message):
        return "question"
    return why
