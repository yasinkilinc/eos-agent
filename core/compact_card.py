"""Build the card that stands in for a compaction result.

Claude Code's own result is a summary plus the skill texts it loads again. The
card holds what a summary loses: the user's messages word for word, what EOS
keeps, the names of the loaded skills and the last answer. It only reads the
transcript; the caller gathers the rest.
"""

import json
import re

CARD_HEAD = "EOS compaction card."

# In characters. A message over MESSAGE_LIMIT keeps its first MESSAGE_HEAD.
MESSAGE_LIMIT = 2_000
MESSAGE_HEAD = 1_500
TOTAL_LIMIT = 8_000
ANSWER_LIMIT = 4_000

# What the harness writes into the transcript as a user message.
_NOT_TYPED = re.compile(
    r"^\s*<(task-notification|local-command"
    r"|system-reminder|bash-|user-prompt-submit-hook)"
    r"|^\s*\[Request interrupted by user(?: for tool use)?\]\s*$"
)
# The row of a slash command. A built-in one starts with the name, a skill or a
# custom command with the message.
_COMMAND = re.compile(r"\s*<command-(name|message)>")
_COMMAND_NAME = re.compile(r"<command-name>/?([^<]+)</command-name>")
_COMMAND_ARGS = re.compile(r"<command-args>(.*)</command-args>", re.DOTALL)
# A block that is one element an IDE extension puts next to the user's own text.
_IDE_BLOCK = re.compile(r"\s*<ide_(\w+)>(?:(?!</ide_\1>).)*</ide_\1>\s*", re.DOTALL)
# How the harness ends a summary when it kept messages after it; the card holds none.
_KEPT_MESSAGES = "The messages after this summary"
# A line with none of these holds nothing for the card.
_MARKS = ('"type":"user"', '"type":"queued_command"', '"name":"Skill"')


def _blocks(content: object) -> list[dict]:
    """The content blocks of a message; none when it is plain text."""
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _typed_content(record: dict) -> object:
    """The content of a record that can hold what the user typed, or None."""
    if record.get("isMeta") or record.get("isCompactSummary"):
        return None
    if record.get("type") == "user":
        human = _dict(record.get("origin")).get("kind") in (None, "human")
        return _dict(record.get("message")).get("content") if human else None
    # A message typed while a turn runs is written as an attachment only.
    queued = _dict(record.get("attachment"))
    if (
        record.get("type") == "attachment"
        and queued.get("type") == "queued_command"
        and queued.get("commandMode") == "prompt"
        and _dict(queued.get("origin")).get("kind") == "human"
        and not queued.get("isMeta")
    ):
        return queued.get("prompt")
    return None


def _text(content: object) -> str:
    """The text of a user message; "" for a tool result."""
    if isinstance(content, str):
        return content
    blocks = _blocks(content)
    if any(block.get("type") == "tool_result" for block in blocks):
        return ""
    parts = [block.get("text") for block in blocks if block.get("type") == "text"]
    return "\n".join(
        part
        for part in parts
        if isinstance(part, str) and part.strip() and not _IDE_BLOCK.fullmatch(part)
    )


def _typed_command(text: str) -> str:
    """A slash command as it was typed; "" when nothing follows its name.
    `/compact` is left out: what follows it can be EOS's own text."""
    name, args = _COMMAND_NAME.search(text), _COMMAND_ARGS.search(text)
    if not name or not args or not args[1].strip() or name[1] == "compact":
        return ""
    return f"/{name[1]} {args[1].strip()}"


def _typed_text(record: dict) -> str:
    """The text the user typed in this record, or ""."""
    text = _text(_typed_content(record))
    if _COMMAND.match(text):
        return _typed_command(text)
    if not text.strip() or text.startswith(CARD_HEAD) or _NOT_TYPED.match(text):
        return ""
    return text


def _skill_names(content: object) -> list[str]:
    """The skills this assistant message loads."""
    names = []
    for block in _blocks(content):
        if block.get("type") != "tool_use" or block.get("name") != "Skill":
            continue
        name = _dict(block.get("input")).get("skill")
        if name and isinstance(name, str):
            names.append(name)
    return names


def _command_skill(record: dict) -> list[str]:
    """The skill or custom command this row loads, when it is one."""
    text = _text(_typed_content(record))
    command, name = _COMMAND.match(text), _COMMAND_NAME.search(text)
    return [name[1]] if command and command[1] == "message" and name else []


def _scan(transcript: str) -> tuple[list[str], list[str]] | None:
    """The typed messages and the loaded skills, or None when the transcript
    cannot be read. One pass, and only the lines that can matter are parsed: a
    transcript can be tens of megabytes."""
    messages: list[str] = []
    skills: dict[str, None] = {}  # a set that keeps the order
    try:
        with open(transcript, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not any(mark in line for mark in _MARKS):
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(record, dict) or record.get("isSidechain"):
                    continue
                if record.get("type") == "assistant":
                    content = _dict(record.get("message")).get("content")
                    skills.update(dict.fromkeys(_skill_names(content)))
                    continue
                skills.update(dict.fromkeys(_command_skill(record)))
                if text := _typed_text(record):
                    messages.append(text)
    except (OSError, ValueError):  # ValueError: a path no file can have
        return None
    return messages, list(skills)


def typed_messages(transcript: str) -> list[str]:
    """What the user typed in the session, word for word, oldest first."""
    found = _scan(transcript)
    return found[0] if found else []


def loaded_skills(transcript: str) -> list[str]:
    """The skills the session loaded, each once, in load order."""
    found = _scan(transcript)
    return found[1] if found else []


def _shorten(message: str) -> str:
    if len(message) <= MESSAGE_LIMIT:
        return message
    size = f"{len(message):,}"
    return (
        f"{message[:MESSAGE_HEAD]} … "
        f"(cut: {size} characters, the rest is in the transcript)"
    )


def _message_section(messages: list[str]) -> str:
    """The numbered messages; the oldest leave until the rest fits."""
    if not messages:
        return ""
    texts = [_shorten(message) for message in messages]
    total, left_out = sum(map(len, texts)), 0
    while total > TOTAL_LIMIT:
        total -= len(texts[left_out])
        left_out += 1
    lines = ["What the user typed, word for word, oldest first:"]
    if left_out == 1:
        lines.append("(1 earlier message left out: read it in the transcript.)")
    elif left_out:
        lines.append(
            f"({left_out:,} earlier messages left out: read them in the transcript.)"
        )
    for number, text in enumerate(texts[left_out:], left_out + 1):
        lines.append(f"[{number}] {text}")
    return "\n".join(lines)


def _answer_section(answer: str) -> str:
    """The last answer. A long one keeps its end, where a question to the user is."""
    answer = answer.rstrip()
    if not answer:
        return ""
    over = len(answer) - ANSWER_LIMIT
    if over > 0:
        cut = f"(cut: the first {over:,} characters are in the transcript) … "
        answer = cut + answer[over:]
    return f"Your last answer, word for word:\n{answer}"


def _own_summary(summary: str) -> str:
    """The summary without the harness's closing paragraph about kept messages."""
    summary = summary.strip()
    head, _, last = summary.rpartition("\n\n")
    while last.lstrip().startswith(_KEPT_MESSAGES):
        summary = head.rstrip()
        head, _, last = summary.rpartition("\n\n")
    return summary


def build(
    *, transcript: str, kept_lines: list[str], summary: str, last_answer: str
) -> str:
    """The card, without its empty sections. "" when the transcript cannot be
    read or there is no summary: the harness's own result is better then."""
    summary = _own_summary(summary)
    found = _scan(transcript) if summary else None
    if found is None:
        return ""
    messages, skills = found
    sections = [
        f"{CARD_HEAD} The conversation before this point was compacted; "
        f"the full transcript is {transcript}.",
        _message_section(messages),
    ]
    if kept_lines:
        sections.append("\n".join(["EOS, kept across the compaction:", *kept_lines]))
    if skills:
        sections.append(
            f"Skills loaded earlier: {', '.join(skills)}. Their text is no longer in "
            "context: load one again with the Skill tool when its work comes up."
        )
    sections.append(f"Summary of the rest:\n{summary}")
    sections.append(_answer_section(last_answer))
    return "\n\n".join(section for section in sections if section)
