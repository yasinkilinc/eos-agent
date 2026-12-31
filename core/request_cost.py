"""What Claude Code sends the model on every call, and what it cost (`eos cost --requests`).

Claude Code's transcripts carry, besides the conversation, a record of each request:
`api-request` (the shape hash, the model, `keep` + `tail`: its messages are its parent
request's first `keep` messages plus the `tail` blobs), `api-request-shape` (the system
prompt and tool definitions behind a shape hash) and `api-request-blob` (one message).
This module rebuilds every request from them -- the harness's format, so like
`core/context_cost.py` it is an integration, not engine logic -- and charges each part
(a heading of the system prompt, the tool definitions, a tool's result, a hook's text...)
its share of the prompt tokens the harness billed for that request: input + cache write
+ cache read. A reply the model wrote is charged its exact output_tokens (the model
counted them); every other part shares what is left by characters. So the parts of a
request sum to what it was billed, and tokens per call is comparable across days: that
is how a context reduction is proven (`--compare`).

Only aggregates, tool names, system-prompt headings and the first line (60 characters at
most, digits masked) of a hook's output are ever returned; the text of a message never is.
"""

from __future__ import annotations

import collections
import json
import re
from datetime import datetime
from pathlib import Path

from core.context.budget import CHARS_PER_TOKEN
from core.context_cost import IMAGE_TOKENS, transcripts_dir
from core.lib import honest

# What a token costs against a fresh input token (the published price ratios).
PRICE = {
    "input": 1.0,
    "cache_write_5m": 1.25,
    "cache_write_1h": 2.0,
    "cache_read": 0.1,
    "output": 5.0,
}
# The other ratios are the same on every model; a cache read is cheaper on these (price page, 2026-12-31).
CACHE_READ_BY_MODEL = {
    "claude-opus-5-5": 0.05,
    "claude-opus-5-6": 0.05,
    "claude-sonnet-5-5": 0.05,
    "claude-sonnet-5-6": 0.05,
    "claude-fable-5-2": 0.025,
}

# A cache break: what the parent had cached and this call did not read, over both.
BREAK_SHARE = 0.10
BREAK_TOKENS = 2000
CACHE_5M_SECONDS = 300
CACHE_1H_SECONDS = 3600
# The rebuild check only looks at requests big enough for the shape's own size not to dominate.
CHECK_MIN_TOKENS = 20000
HOOK_LINE_CHARS = 60

_REMINDER = [
    (
        "CLAUDE.md / rules",
        r"Contents of |codebase and user instructions|\.claude/rules",
    ),
    ("skill listing", r"skills are available|following skills"),
    ("invoked skill bodies", r"skills were invoked|Base directory for this skill"),
    ("deferred tools / agents list", r"deferred tools|Available agent types"),
    (
        "hook output",
        r"hook (success|additional context|feedback|blocking)|PostToolBatch|UserPromptSubmit|SessionStart",
    ),
    (
        "file changed / read notices",
        r"was modified|changed on disk|Called the Read tool|file state",
    ),
    ("todo / task reminders", r"TodoWrite|task tools|todo list"),
]
_OTHER = [
    ("compaction summary", r"session is being continued from a previous conversation"),
    ("skill body (Skill tool)", r"^Base directory for this skill|Launching skill"),
    ("subagent report / notification", r"<task-notification>|agent-message"),
    ("hook output", r"hook (success|additional context|feedback|blocking)|Stop hook"),
    ("slash command", r"<command-name>|<command-message>"),
]
# Claude Code (SDK) puts these harness sections in one user text block with the SessionStart
# output; each line here starts a section that runs to the next one.
_SECTIONS = [
    (
        "skill body (re-attached after compaction)",
        r"The following skills were invoked EARLIER",
    ),
    ("skill listing", r"The following skills are available"),
    (
        "agent and deferred tool lists",
        r"Available agent types|The following deferred tools",
    ),
    (
        "environment",
        r"# (?:Environment|Language|MCP Server Instructions|VSCode Extension Context)\b",
    ),
    (
        "hook output",
        r"\S[^\n]{0,60}hook (?:success|additional context|blocking error|feedback)",
    ),
]
_SECTION_START = re.compile(
    "|".join(f"(?P<s{i}>^{p})" for i, (_, p) in enumerate(_SECTIONS)), re.M
)
_HOOK_KINDS = r"hook (?:success|additional context|blocking error|feedback)"
_HOOK_SPLIT = re.compile(rf"\n(?=\S[^\n]{{0,60}}{_HOOK_KINDS})")
_HOOK_HEADER = re.compile(rf"[\w:.\-]+ {_HOOK_KINDS}")
_REMINDER_BLOCK = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_HEADING = re.compile(r"(?m)^#{1,2} (.{1,60})$")
_OPEN_TAG = len("<system-reminder>")

OTHER_TEXT = "(other user text)"
HOOK_NO_HEADER = "(hook output, no header line)"
UNSEEN_OUTPUT = "not in the transcript (mostly thinking)"
UNRESOLVED_PART = "unresolved history (blobs not in the transcript)"


# -- reading a transcript --------------------------------------------------------------------


def _chars(value) -> int:
    return len(value) if isinstance(value, str) else len(json.dumps(value, ensure_ascii=False))


def _stamp(text) -> tuple[float, str]:
    """(epoch seconds, the local day) of a record's timestamp; (0, '') when it has none."""
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        return moment.timestamp(), moment.astimezone().strftime("%Y-%m-%d")
    except ValueError:
        return 0.0, ""


def _read(path: Path) -> dict:
    """The records of one transcript the rebuild needs, each kept once by its key."""
    data = {
        "requests": [],
        "blobs": {},
        "shapes": {},
        "replies": {},
        "contents": collections.defaultdict(list),
        "output": {},
        "results": {},
    }
    try:
        handle = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return data
    with handle:
        for line in handle:
            if '"api-request' not in line and '"user"' not in line and '"assistant"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            kind = entry.get("type")
            message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
            if kind == "api-request":
                data["requests"].append(entry)
            elif kind == "api-request-blob":
                data["blobs"][entry.get("hash")] = entry.get("message")
            elif kind == "api-request-shape":
                data["shapes"][entry.get("shapeHash")] = entry.get("shape") or {}
            elif kind == "user":
                content = message.get("content")
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        data["results"][block.get("tool_use_id")] = block
            elif kind == "assistant":
                _reply_record(data, entry, message)
    return data


def _reply_record(data: dict, entry: dict, message: dict) -> None:
    """One streamed record of a reply: its blocks join the message's, its output_tokens
    only ever raise the message's (the last record carries the final count)."""
    blocks = message.get("content") or []
    usage = message.get("usage") if isinstance(message.get("usage"), dict) else None
    output = int((usage or {}).get("output_tokens") or 0)
    data["contents"][message.get("id")].extend(blocks)
    data["output"][message.get("id")] = max(data["output"].get(message.get("id"), 0), output)
    ref = entry.get("requestRef")
    if ref is None:
        return
    reply = data["replies"].setdefault(
        ref,
        {
            "id": message.get("id"),
            "usage": dict(usage) if usage else None,
            "content": [],
            "model": message.get("model"),
        },
    )
    reply["content"].extend(blocks)


def rebuild(path: str | Path) -> list[dict]:
    """Every request of a transcript with its messages rebuilt, in file order: the request,
    `messages`, `parent` (the response id it continues), `orphan`, `unresolved` (tail hashes
    nothing explained), `reply` (None when it never got a response)."""
    return list(_rebuild(_read(Path(path))))


def _rebuild(data: dict):
    blobs, results = data["blobs"], data["results"]
    last_of: dict = {}  # querySource -> response id of its last answered request
    last_msgs: dict = {}  # querySource -> (messages, prev) of its last request, answered or not
    state: dict = {}  # response id -> (messages, prev) of the request it answered
    for request in data["requests"]:
        reply = data["replies"].get(request.get("id"))
        if reply and reply["usage"] is not None:
            reply["usage"]["output_tokens"] = data["output"].get(reply["id"], 0)
        thread = request.get("thread") or {}
        source = request.get("querySource")
        keep = int(request.get("keep") or 0)
        parent = thread.get("previous_message_id") if thread.get("type") == "continue" else None
        orphan = False
        if parent in state:
            base, prev = state[parent]
        elif keep:  # a create with kept messages, a retry, or a version that wrote no `thread`
            base, prev = last_msgs.get(source, ([], None))
            orphan = bool(parent) or not base
            parent = parent or last_of.get(source)
        else:
            base, prev = [], None
        messages = base[:keep]
        parent_blocks = data["contents"].get(parent) if parent else None
        reply_used = result_used = False
        unresolved = 0
        for name in request.get("tail") or []:
            if name in blobs:
                messages.append(blobs[name])
            elif parent_blocks is not None and not reply_used:
                messages.append(
                    {
                        "role": "assistant",
                        "content": parent_blocks,
                        "_tokens": data["output"].get(parent, 0),
                    }
                )
                reply_used = True
            elif parent_blocks is not None and not result_used:
                ids = [b.get("id") for b in parent_blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
                messages.append(
                    {
                        "role": "user",
                        "content": [results[i] for i in ids if i in results],
                    }
                )
                result_used = True
            else:
                messages.append({"role": "unknown", "content": []})
                unresolved += 1
        answered = bool(reply and reply["usage"])
        yield {
            "request": request,
            "messages": messages,
            "parent": parent,
            "orphan": orphan,
            "unresolved": unresolved,
            "reply": reply if answered else None,
            "prev": prev,
            "edited": keep < len(base),
        }
        if not answered:
            last_msgs[source] = (messages, last_msgs.get(source, ([], None))[1])
            continue
        stamp, _ = _stamp(request.get("timestamp"))
        here = (
            messages,
            {
                "usage": reply["usage"],
                "ts": stamp,
                "shape": request.get("shapeHash"),
                "model": _model(request, reply),
            },
        )
        last_of[source] = reply["id"]
        last_msgs[source] = here
        if reply["id"]:
            state[reply["id"]] = here


def _model(request: dict, reply: dict) -> str | None:
    return (request.get("params") or {}).get("model") or reply.get("model")


# -- what a request is made of ---------------------------------------------------------------


def _classify(table, text: str, default: str) -> str:
    head = text[:600]
    return next((name for name, pattern in table if re.search(pattern, head)), default)


def _shape_info(shape: dict) -> dict:
    """The sections of a shape's system prompt (by heading) and its tool definitions, in characters."""
    sections = []
    for i, block in enumerate(shape.get("system") or []):
        text = block.get("text") or "" if isinstance(block, dict) else str(block)
        heads = [(m.start(), m.group(1).strip()) for m in _HEADING.finditer(text)]
        if not heads or heads[0][0] > 0:
            heads.insert(0, (0, f"system[{i}] (before first heading)"))
        for j, (start, heading) in enumerate(heads):
            end = heads[j + 1][0] if j + 1 < len(heads) else len(text)
            sections.append((heading, end - start))
    tools = [(tool.get("name") or "?", _chars(tool)) for tool in shape.get("tools") or [] if isinstance(tool, dict)]
    return {
        "sections": sections,
        "tools": tools,
        "chars": sum(n for _, n in sections) + sum(n for _, n in tools),
    }


def _sections(text: str) -> list[tuple[str, str]]:
    """(category, text) pieces of a user text: hook output or a typed prompt is split at each
    harness section it carries (skill list, agent list, environment, re-attached skills, another
    hook); a compaction summary, a skill body or a report stays whole."""
    category = _classify(_OTHER, text.lstrip(), "typed prompt / other")
    starts = list(_SECTION_START.finditer(text)) if category in ("hook output", "typed prompt / other") else []
    if not starts:
        return [(category, text)]
    out = []
    head = text[: starts[0].start()]
    if head.strip():
        out.append((_classify(_OTHER, head.lstrip(), "typed prompt / other"), head))
    for match, end in zip(starts, [m.start() for m in starts[1:]] + [len(text)]):
        index = int(match.lastgroup[1:])
        out.append((_SECTIONS[index][0], text[match.start() : end]))
    return out


def _hook_lines(text: str, category: str) -> list[tuple[str, int]]:
    """A user text's segments as (label, characters): a hook's header line and the start of its
    text, digits masked; anything else only by its kind, never by what it says."""
    out = []
    for segment in _HOOK_SPLIT.split(text):
        segment = segment.strip()
        if not segment:
            continue
        if _HOOK_HEADER.match(segment):
            label = re.sub(r"\d", "#", segment.split("\n", 1)[0][:HOOK_LINE_CHARS])
        else:
            label = HOOK_NO_HEADER if category == "hook output" else OTHER_TEXT
        out.append((label, len(segment)))
    return out


def _message_items(message: dict, tool_names: dict) -> tuple[list, list, list]:
    """(parts, hook lines, exact parts) of one message: (part, characters) pairs, and for a
    reply the model wrote (part, tokens) pairs, its output_tokens split over its blocks.
    """
    content = message.get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content or ""}]
    blocks = [b if isinstance(b, dict) else {"type": "text", "text": str(b)} for b in blocks]
    role = message.get("role")
    tokens = message.get("_tokens") or 0
    if tokens:
        kinds: collections.Counter = collections.Counter()
        for block in blocks:
            kind = block.get("type")
            if kind == "tool_use":
                tool_names[block.get("id")] = block.get("name")
                kinds[f"tool input: {block.get('name')}"] += max(1, _chars(block.get("input")))
            elif kind in ("thinking", "redacted_thinking"):
                kinds["assistant thinking"] += max(1, _chars(block.get("thinking") or block.get("signature") or ""))
            else:
                kinds["assistant text"] += max(1, _chars(block.get("text") or ""))
        weight = sum(kinds.values())
        return [], [], [(part, tokens * n / weight) for part, n in kinds.items()]
    items, hooks = [], []
    for block in blocks:
        kind = block.get("type")
        if kind == "tool_use":
            tool_names[block.get("id")] = block.get("name")
            items.append((f"tool input: {block.get('name')}", _chars(block.get("input"))))
        elif kind == "tool_result":
            items.append(
                (
                    f"tool result: {tool_names.get(block.get('tool_use_id'), '?')}",
                    _chars(block.get("content")),
                )
            )
        elif kind in ("thinking", "redacted_thinking"):
            items.append(
                (
                    "assistant thinking",
                    _chars(block.get("thinking") or block.get("data") or ""),
                )
            )
        elif kind == "text":
            text = block.get("text") or ""
            if role == "assistant":
                items.append(("assistant text", len(text)))
                continue
            reminders = _REMINDER_BLOCK.findall(text)
            for reminder in reminders:
                items.append(
                    (
                        "reminder: " + _classify(_REMINDER, reminder[_OPEN_TAG:], "other reminder"),
                        len(reminder),
                    )
                )
            rest = _REMINDER_BLOCK.sub("", text) if reminders else text
            if not rest.strip() and reminders:
                continue
            for category, section in _sections(rest):
                items.append((f"user text: {category}", len(section)))
                if category in ("hook output", "typed prompt / other"):
                    hooks.extend(_hook_lines(section, category))
        elif kind == "image":
            items.append(("image", IMAGE_TOKENS * CHARS_PER_TOKEN))
        else:
            items.append((f"block: {kind}", _chars(block)))
    return items, hooks, []


# -- charging one request --------------------------------------------------------------------


def _usage(reply: dict) -> dict:
    usage = reply["usage"]
    created = usage.get("cache_creation") or {}
    write = int(usage.get("cache_creation_input_tokens") or 0)
    write_5m = int(created.get("ephemeral_5m_input_tokens") or 0)
    write_1h = int(created.get("ephemeral_1h_input_tokens") or 0)
    if not write_5m and not write_1h:
        write_5m = write
    return {
        "input": int(usage.get("input_tokens") or 0),
        "cache_write_5m": write_5m,
        "cache_write_1h": write_1h,
        "cache_read": int(usage.get("cache_read_input_tokens") or 0),
        "output": int(usage.get("output_tokens") or 0),
        "write": write,
    }


def _read_ratio(model: str | None) -> float:
    for name, ratio in CACHE_READ_BY_MODEL.items():
        if (model or "").startswith(name):
            return ratio
    return PRICE["cache_read"]


def _break(built: dict, usage: dict, stamp: float) -> tuple[str, int] | None:
    """(cause, tokens the cache had to rewrite) when this call read much less than its parent cached."""
    prev = built["prev"]
    if prev is None:
        return None
    before = prev["usage"]
    cached = int(before.get("cache_read_input_tokens") or 0) + int(before.get("cache_creation_input_tokens") or 0)
    miss = cached - usage["cache_read"]
    if miss <= BREAK_SHARE * cached or miss <= BREAK_TOKENS:
        return None
    request, gap = built["request"], stamp - prev["ts"]
    if prev["shape"] != request.get("shapeHash"):
        cause = "system/tools changed"
    elif _model(request, built["reply"]) != prev["model"]:
        cause = "model changed"
    elif built["edited"]:
        cause = "messages rewritten (compact/edit)"
    elif gap > CACHE_1H_SECONDS:
        cause = "idle > 1h (cache expired)"
    elif gap > CACHE_5M_SECONDS and (before.get("cache_creation") or {}).get("ephemeral_5m_input_tokens"):
        cause = "idle > 5m on a 5m cache"
    else:
        cause = "other"
    return cause, miss


def _writes(usage: dict, broke: tuple[str, int] | None, cold: bool, summarised: bool) -> dict:
    """What this call wrote to the cache, by cause; sums to its billed write."""
    write = usage["write"]
    if cold:
        return {"after compaction" if summarised else "session start": write}
    again = min(broke[1], write) if broke else 0
    causes = {broke[0]: again} if broke else {}
    causes["new content"] = write - again
    return causes


def _output(content: list, billed: int) -> dict:
    """The billed output by what was written: the visible blocks at the engine's characters
    per token, and what they do not explain under its own name."""
    parts: collections.Counter = collections.Counter()
    for block in content:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind == "tool_use":
            parts[f"tool input: {block.get('name')}"] += _chars(block.get("input")) / CHARS_PER_TOKEN
        elif kind == "text":
            parts["assistant text"] += len(block.get("text") or "") / CHARS_PER_TOKEN
        elif kind == "thinking":
            parts["assistant thinking"] += len(block.get("thinking") or "") / CHARS_PER_TOKEN
    seen = sum(parts.values())
    if seen > billed:
        return {part: n * billed / seen for part, n in parts.items()}
    parts[UNSEEN_OUTPUT] = billed - seen
    return parts


class _Charger:
    """Charges the requests of one transcript; a message is itemised once however many requests carry it."""

    def __init__(self, shapes: dict):
        self.shapes = shapes
        self.shape_info: dict = {}
        self.items: dict = {}
        self.tool_names: dict = {}

    def _info(self, name) -> dict:
        if name not in self.shape_info:
            self.shape_info[name] = _shape_info(self.shapes.get(name) or {})
        return self.shape_info[name]

    def _of(self, message: dict):
        key = id(message)
        if key not in self.items:
            self.items[key] = (message, *_message_items(message, self.tool_names))
        return self.items[key]

    def charge(self, built: dict, stamp: float, day: str) -> dict:
        request, reply = built["request"], built["reply"]
        usage = _usage(reply)
        total = usage["input"] + usage["write"] + usage["cache_read"]
        info = self._info(request.get("shapeHash"))
        parts: collections.Counter = collections.Counter()
        chars: collections.Counter = collections.Counter()
        hooks: collections.Counter = collections.Counter()
        exact: collections.Counter = collections.Counter()
        for heading, n in info["sections"]:
            chars[f"system: {heading}"] += n
        chars["tools: definitions"] += sum(n for _, n in info["tools"])
        for message in built["messages"]:
            _, items, lines, replied = self._of(message)
            for part, n in items:
                chars[part] += n
            for label, n in lines:
                hooks[label] += n
            for part, tokens in replied:
                exact[part] += tokens
        spent = min(sum(exact.values()), total)
        scale = spent / sum(exact.values()) if exact else 0
        for part, tokens in exact.items():
            parts[part] += tokens * scale
        rest, weight = total - spent, sum(chars.values()) or 1
        holes = any(m.get("role") == "unknown" for m in built["messages"])
        if holes:
            # The transcript never wrote those messages' blobs: what they cost is what the
            # known parts do not explain, at the engine's characters-per-token estimate.
            known = min(rest, weight / CHARS_PER_TOKEN)
            parts[UNRESOLVED_PART] += rest - known
            rest = known
        for part, n in chars.items():
            parts[part] += rest * n / weight
        broke = _break(built, usage, stamp)
        cold = built["prev"] is None
        return {
            "writes": _writes(usage, broke, cold, "user text: compaction summary" in parts),
            "output_parts": _output(reply["content"], usage["output"]),
            "group": "main" if request.get("querySource") == "sdk" else "subagent",
            "day": day,
            "usage": usage,
            "read_cost": usage["cache_read"] * _read_ratio(_model(request, reply)),
            "prompt": total,
            "parts": parts,
            "system": {part[8:]: rest * n / weight for part, n in chars.items() if part.startswith("system: ")},
            "hooks": {label: rest * n / weight for label, n in hooks.items()},
            "tools": info["tools"],
            "shape": request.get("shapeHash"),
            "used": [b.get("name") for b in reply["content"] if isinstance(b, dict) and b.get("type") == "tool_use"],
            "ratio": (sum(chars.values()) / rest if rest > 0 and total > CHECK_MIN_TOKENS and not holes else None),
            "break": broke,
            "cold": usage["write"] if cold else None,
            "orphan": built["orphan"],
            "unresolved": built["unresolved"],
            "holes": holes,
        }


class _Totals:
    """Everything the report prints, summed over the requests added."""

    def __init__(self):
        self.calls = collections.Counter()
        self.prompt = collections.Counter()  # group -> prompt tokens
        self.usage = collections.Counter()
        self.read_cost = 0.0  # cache reads, each at its model's ratio
        self.parts: collections.Counter = collections.Counter()
        self.system: collections.Counter = collections.Counter()
        self.hooks: collections.Counter = collections.Counter()
        self.carried: collections.Counter = collections.Counter()
        self.tool_chars: collections.Counter = collections.Counter()
        self.tool_size: dict = {}
        self.used: collections.Counter = collections.Counter()
        self.shapes: set = set()
        self.breaks: collections.Counter = collections.Counter()
        self.lost: collections.Counter = collections.Counter()
        self.cold: collections.Counter = collections.Counter()
        self.cold_calls: collections.Counter = collections.Counter()
        self.writes: collections.Counter = collections.Counter()
        self.write_calls: collections.Counter = collections.Counter()
        self.output_parts: collections.Counter = collections.Counter()
        self.ratios: list = []
        self.orphans = self.unresolved = self.holes = 0

    def add(self, c: dict) -> None:
        group = c["group"]
        self.calls[group] += 1
        self.prompt[group] += c["prompt"]
        for key in PRICE:
            self.usage[key] += c["usage"][key]
        self.read_cost += c["read_cost"]
        self.parts.update(c["parts"])
        self.system.update(c["system"])
        self.hooks.update(c["hooks"])
        for name, n in c["tools"]:
            self.carried[name] += 1
            self.tool_chars[name] += n
            self.tool_size[name] = n
        self.used.update(name for name in c["used"] if name)
        self.shapes.add(c["shape"])
        if c["break"]:
            self.breaks[(group, c["break"][0])] += 1
            self.lost[(group, c["break"][0])] += c["break"][1]
        if c["cold"] is not None:
            self.cold[group] += c["cold"]
            self.cold_calls[group] += 1
        for cause, tokens in c["writes"].items():
            if tokens:
                self.writes[(group, cause)] += tokens
                self.write_calls[(group, cause)] += 1
        self.output_parts.update(c["output_parts"])
        if c["ratio"] is not None:
            self.ratios.append(c["ratio"])
        self.orphans += c["orphan"]
        self.unresolved += c["unresolved"]
        self.holes += c["holes"]

    @property
    def n(self) -> int:
        return sum(self.calls.values())


# -- the report ------------------------------------------------------------------------------


def _files(folder: Path, since: str) -> list[Path]:
    found = sorted(folder.glob("*.jsonl")) + sorted(folder.glob("*/subagents/*.jsonl"))
    if not since:
        return found
    start = datetime.strptime(since, "%Y-%m-%d").timestamp()
    out = []
    for path in found:
        try:
            if path.stat().st_mtime >= start:
                out.append(path)
        except OSError:
            continue
    return out


def _quantiles(values: list[float]) -> dict:
    if not values:
        return {"p10": None, "median": None, "p90": None}
    ordered = sorted(values)
    pick = lambda q: round(ordered[int(q * (len(ordered) - 1))], 2)  # noqa: E731
    return {"p10": pick(0.1), "median": pick(0.5), "p90": pick(0.9)}


def _rows(counter: collections.Counter, total: float, calls: int, key: str) -> list[dict]:
    return [
        {
            key: name,
            "tokens": round(value),
            "share": round(value / total, 4) if total else None,
            "tokens_per_call": round(value / calls) if calls else None,
        }
        for name, value in counter.most_common()
        if round(value) > 0
    ]


def report(
    project_root: str | Path,
    *,
    transcripts: str | Path | None = None,
    since: str = "",
    until: str = "",
    compare: str = "",
) -> dict:
    root = Path(project_root).expanduser().resolve()
    folder = Path(transcripts) if transcripts else transcripts_dir(root)
    files = _files(folder, since)
    whole, before, after = _Totals(), _Totals(), _Totals()
    for path in files:
        data = _read(path)
        charger = _Charger(data["shapes"])
        for built in _rebuild(data):
            if built["reply"] is None:
                continue
            stamp, day = _stamp(built["request"].get("timestamp"))
            if not day or (since and day < since) or (until and day > until):
                continue
            charged = charger.charge(built, stamp, day)
            whole.add(charged)
            if compare:
                (before if day < compare else after).add(charged)
    return _assemble(folder, files, since, until, compare, whole, before, after)


def _assemble(
    folder,
    files,
    since,
    until,
    compare,
    whole: _Totals,
    before: _Totals,
    after: _Totals,
) -> dict:
    n = whole.n
    priced = {key: whole.usage[key] * weight for key, weight in PRICE.items()}
    priced["cache_read"] = whole.read_cost
    money = sum(priced.values())
    total = sum(whole.parts.values())
    chain = sum(whole.tool_chars.values())
    tools = [
        {
            "name": name,
            "chars": whole.tool_size[name],
            "calls_carried": whole.carried[name],
            "times_used": whole.used[name],
            "share": round(whole.tool_chars[name] / chain, 4) if chain else None,
        }
        for name, _ in whole.tool_chars.most_common()
    ]
    return {
        "transcripts": str(folder),
        "since": since or None,
        "until": until or None,
        "files": len(files),
        "calls": {"main": whole.calls["main"], "subagent": whole.calls["subagent"]},
        "rebuild": {
            "chars_per_token": _quantiles(whole.ratios),
            "requests_checked": len(whole.ratios),
            "orphans": whole.orphans,
            "unresolved_tail": whole.unresolved,
            "requests_with_unresolved_history": whole.holes,
        },
        "usage": {key: whole.usage[key] for key in PRICE},
        "cost_share": {key: round(value / money, 4) if money else None for key, value in priced.items()},
        "cache_read_ratio": (
            round(whole.read_cost / whole.usage["cache_read"], 4) if whole.usage["cache_read"] else None
        ),
        "parts": _rows(whole.parts, total, n, "part"),
        "system_prompt": _rows(whole.system, total, n, "heading"),
        "hook_lines": _rows(whole.hooks, total, n, "line"),
        "tools": {"distinct_shapes": len(whole.shapes), "definitions": tools},
        "cache_breaks": [
            {
                "group": g,
                "cause": c,
                "count": whole.breaks[(g, c)],
                "tokens": whole.lost[(g, c)],
            }
            for (g, c) in sorted(whole.breaks, key=lambda k: -whole.lost[k])
        ],
        "cache_writes": [
            {
                "group": g,
                "cause": c,
                "calls": whole.write_calls[(g, c)],
                "tokens": tokens,
                "share": round(tokens / sum(whole.writes.values()), 4),
            }
            for (g, c), tokens in whole.writes.most_common()
        ],
        "output_parts": _rows(whole.output_parts, whole.usage["output"], n, "part"),
        "cold_starts": {g: {"calls": whole.cold_calls[g], "tokens": whole.cold[g]} for g in ("main", "subagent")},
        "compare": _compare(compare, before, after) if compare else None,
        "provenance": PROVENANCE,
    }


def _side(t: _Totals) -> dict:
    return {
        "calls": t.n,
        "main_calls": t.calls["main"],
        "prompt_tokens_per_call": round(sum(t.prompt.values()) / t.n) if t.n else None,
        "main_prompt_tokens_per_call": (round(t.prompt["main"] / t.calls["main"]) if t.calls["main"] else None),
    }


def _compare(date: str, before: _Totals, after: _Totals) -> dict:
    """Per part, tokens per call before and after `date`: the metric that survives a change in how many calls ran."""
    per = lambda t, part: round(t.parts[part] / t.n, 1) if t.n else None  # noqa: E731
    rows = []
    for part in set(before.parts) | set(after.parts):
        was, now = per(before, part), per(after, part)
        rows.append(
            {
                "part": part,
                "before": was,
                "after": now,
                "delta": (round(now - was, 1) if was is not None and now is not None else None),
            }
        )
    rows.sort(key=lambda r: -abs(r["delta"] if r["delta"] is not None else max(r["before"] or 0, r["after"] or 0)))
    return {"date": date, "before": _side(before), "after": _side(after), "parts": rows}


PROVENANCE = {
    "files": honest.MEASURED,
    "calls": honest.MEASURED,
    "rebuild.chars_per_token": honest.DERIVED,
    "rebuild.requests_checked": honest.MEASURED,
    "rebuild.orphans": honest.MEASURED,
    "rebuild.unresolved_tail": honest.MEASURED,
    "rebuild.requests_with_unresolved_history": honest.MEASURED,
    "usage": honest.MEASURED,
    "cost_share": honest.DERIVED,
    "cache_read_ratio": honest.DERIVED,
    "parts[]": honest.DERIVED,
    "system_prompt[]": honest.DERIVED,
    "hook_lines[]": honest.DERIVED,
    "tools.distinct_shapes": honest.MEASURED,
    "tools.definitions[].chars": honest.MEASURED,
    "tools.definitions[].calls_carried": honest.MEASURED,
    "tools.definitions[].times_used": honest.MEASURED,
    "tools.definitions[].share": honest.DERIVED,
    "cache_breaks[]": honest.MEASURED,
    "cache_writes[]": honest.MEASURED,
    "output_parts[]": honest.DERIVED,
    "cold_starts": honest.MEASURED,
    "compare.before": honest.MEASURED,
    "compare.after": honest.MEASURED,
    "compare.parts[]": honest.DERIVED,
}


# -- the text --------------------------------------------------------------------------------


def _pct(value) -> str:
    return "—" if value is None else f"~{value:.1%}"


def _tok(value) -> str:
    return "—" if value is None else f"~{value / 1e6:.1f}M" if abs(value) >= 1e6 else f"~{value / 1e3:.0f}k"


def _table(rows: list[dict], key: str, limit: int) -> list[str]:
    return [
        f"  {_pct(r['share']):>7}{_tok(r['tokens']):>9}{'—' if r['tokens_per_call'] is None else format(r['tokens_per_call'], ','):>10}  {r[key]}"
        for r in rows[:limit]
    ]


def render(data: dict, limit: int = 20) -> str:
    calls = data["calls"]
    if not calls["main"] and not calls["subagent"]:
        return f"No api-request records with a response in {data['transcripts']} ({data['files']} transcript file(s) read)."
    ratio = data["rebuild"]["chars_per_token"]
    read_ratio = PRICE["cache_read"] if data["cache_read_ratio"] is None else data["cache_read_ratio"]
    window = f"{data['since'] or 'the start'} .. {data['until'] or 'now'}"
    lines = [
        f"rebuild check: chars per billed token p10 {ratio['p10']}, median {ratio['median']}, p90 {ratio['p90']} "
        f"(over {data['rebuild']['requests_checked']} large requests); continuations without a known parent "
        f"{data['rebuild']['orphans']}; tail entries not found {data['rebuild']['unresolved_tail']}; "
        f"requests carrying such a gap {data['rebuild']['requests_with_unresolved_history']} (their gap is its own part)",
        f"window {window}: {data['files']} transcript file(s)",
        f"calls: main={calls['main']} subagent={calls['subagent']}",
        "",
        "measured tokens and price-weighted share (input 1, cache write 5m 1.25, 1h 2, "
        f"cache read {read_ratio:g}, output 5; the read price is the models' own):",
    ]
    for key in PRICE:
        lines.append(f"  {key:<15}{data['usage'][key] / 1e6:9.1f}M   cost share {_pct(data['cost_share'][key])}")
    head = f"  {'share':>7}{'tokens':>9}{'per call':>10}  "
    lines += [
        "",
        "parts, by share of all prompt tokens (~ is estimated from characters; the sum is what was billed):",
        head + "part",
    ] + _table(data["parts"], "part", limit)
    lines += ["", "system prompt, by heading:", head + "heading"] + _table(data["system_prompt"], "heading", 12)
    lines += [
        "",
        "hook output and other user text, by first line (digits masked):",
        head + "line",
    ]
    lines += _table(data["hook_lines"], "line", limit)
    tools = data["tools"]
    lines += [
        "",
        f"tool definitions ({tools['distinct_shapes']} distinct shape(s)); chars in one request, calls that "
        "carried it, times the model used it, share of all definition characters sent:",
        f"  {'chars':>7}{'carried':>9}{'used':>7}{'share':>8}  tool",
    ]
    lines += [
        f"  {t['chars']:>7}{t['calls_carried']:>9}{t['times_used']:>7}{_pct(t['share']):>8}  {t['name']}"
        for t in tools["definitions"][:15]
    ]
    lines += ["", "cache breaks (the prefix the cache had to rewrite):"]
    lines += [
        f"  {b['group']:<9}{b['cause']:<36}{b['count']:>6} times{b['tokens'] / 1e6:>9.1f}M tokens"
        for b in data["cache_breaks"]
    ] or ["  none"]
    lines += ["", "cache writes, by cause (the sum is what was billed):"]
    lines += [
        f"  {w['share']:>7.1%}{w['tokens'] / 1e6:>8.1f}M{w['calls']:>8} calls  {w['group']:<9}{w['cause']}"
        for w in data["cache_writes"]
    ] or ["  none"]
    lines += ["", "output, by what was written (~ is estimated from characters; the sum is what was billed):"]
    lines += [head + "part"] + _table(data["output_parts"], "part", 10) + [""]
    cold = data["cold_starts"]
    lines.append(
        f"cold starts: main {cold['main']['calls']} ({cold['main']['tokens'] / 1e6:.1f}M tokens written), "
        f"subagent {cold['subagent']['calls']} ({cold['subagent']['tokens'] / 1e6:.1f}M)"
    )
    if data["compare"]:
        lines += [""] + _render_compare(data["compare"], limit)
    return "\n".join(lines)


def _render_compare(cmp: dict, limit: int) -> list[str]:
    def num(value, spec=",.0f"):
        return "—" if value is None else format(value, spec)

    was, now = cmp["before"], cmp["after"]
    lines = [
        f"compare at {cmp['date']}: before it {was['calls']} calls, from it on {now['calls']} calls; "
        "tokens per call:",
        f"  prompt tokens per call, all calls  {num(was['prompt_tokens_per_call']):>10} -> {num(now['prompt_tokens_per_call']):>10}",
        f"  prompt tokens per call, main only  {num(was['main_prompt_tokens_per_call']):>10} -> {num(now['main_prompt_tokens_per_call']):>10}",
        f"  {'before':>9}{'after':>9}{'delta':>9}  part (largest change first)",
    ]
    lines += [
        f"  {num(r['before'], ',.0f'):>9}{num(r['after'], ',.0f'):>9}{num(r['delta'], '+,.0f'):>9}  {r['part']}"
        for r in cmp["parts"][:limit]
    ]
    return lines
