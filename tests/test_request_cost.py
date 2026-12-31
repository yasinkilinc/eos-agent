"""`eos cost --requests`: what Claude Code sends the model, rebuilt from the transcripts'
api-request records, charged the tokens the harness billed, and compared across a date.

The transcripts here are small synthetic ones in the harness's record format: an
`api-request` (messages = its parent's first `keep` messages + `tail` blob hashes),
`api-request-shape` (system + tools), `api-request-blob`, the assistant record that
answers it (`requestRef`), and the user record that carries a tool's result.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from core import request_cost
from core.context.budget import CHARS_PER_TOKEN
from core.lib import honest

REPO = Path(__file__).resolve().parents[1]
D1, D2, D3 = "2026-12-01", "2026-12-02", "2026-12-03"


@pytest.fixture(autouse=True)
def _utc(monkeypatch):
    """Dates are the local day of a request's timestamp; pin the zone so the fixtures' days hold."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


class Transcript:
    """Builds one transcript file record by record."""

    def __init__(self):
        self.events = []

    def shape(self, name="s1", system="# Role\nyou help", tools=("Bash",)):
        self.events.append(
            {
                "type": "api-request-shape",
                "shapeHash": name,
                "timestamp": f"{D1}T00:00:00Z",
                "shape": {
                    "system": [{"type": "text", "text": system}],
                    "tools": [{"name": n, "description": "d" * 40, "input_schema": {}} for n in tools],
                },
            }
        )
        return self

    def blob(self, name, role, content):
        self.events.append(
            {
                "type": "api-request-blob",
                "hash": name,
                "message": {"role": role, "content": content},
            }
        )
        return self

    def request(
        self,
        rid,
        ts,
        *,
        keep=0,
        tail=(),
        shape="s1",
        model="claude-a",
        source="sdk",
        thread=None,
        version="2.1.332",
    ):
        record = {
            "type": "api-request",
            "id": rid,
            "timestamp": ts,
            "version": version,
            "querySource": source,
            "shapeHash": shape,
            "params": {"model": model},
            "keep": keep,
            "tail": list(tail),
            "cacheControl": [],
        }
        if thread is not None:
            record["thread"] = thread
        self.events.append(record)
        return self

    def reply(
        self,
        rid,
        mid,
        ts,
        content,
        *,
        read=0,
        write=0,
        fresh=0,
        output=(1,),
        model="claude-a",
        write_5m=None,
        write_1h=None,
    ):
        """One assistant record per content block, as the harness streams them; `output` is
        the running output_tokens each record carries."""
        for i, block in enumerate(content):
            usage = {
                "input_tokens": fresh,
                "cache_creation_input_tokens": write,
                "cache_read_input_tokens": read,
                "output_tokens": output[min(i, len(output) - 1)],
                "cache_creation": {
                    "ephemeral_5m_input_tokens": (write if write_5m is None else write_5m),
                    "ephemeral_1h_input_tokens": 0 if write_1h is None else write_1h,
                },
            }
            self.events.append(
                {
                    "type": "assistant",
                    "requestRef": rid,
                    "timestamp": ts,
                    "message": {
                        "id": mid,
                        "model": model,
                        "role": "assistant",
                        "usage": usage,
                        "content": [block],
                    },
                }
            )
        return self

    def result(self, tool_use_id, text):
        self.events.append(
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_use_id,
                            "content": text,
                        }
                    ],
                },
            }
        )
        return self

    def save(self, folder, name="s.jsonl"):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text("\n".join(json.dumps(e) for e in self.events) + "\n", encoding="utf-8")
        return path


def _text(t):
    return {"type": "text", "text": t}


def _tool(i, command="ls", name="Bash"):
    return {"type": "tool_use", "id": i, "name": name, "input": {"command": command}}


def _user(t):
    return [_text(t)]


def _continue(mid):
    return {"type": "continue", "previous_message_id": mid}


def _seeded(n=1):
    """A transcript with the default shape and `n` one-line user blobs u1..un."""
    t = Transcript().shape()
    for i in range(1, n + 1):
        t.blob(f"u{i}", "user", _user(f"question {i}"))
    return t


# -- rebuilding the messages of a request ---------------------------------------------------


def test_a_continue_request_is_its_parents_messages_plus_the_tail(tmp_path):
    t = _seeded()
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "msg1", f"{D1}T10:00:01Z", [_tool("t1")], write=100)
    t.result("t1", "file list")
    t.request(
        "r2",
        f"{D1}T10:00:05Z",
        thread=_continue("msg1"),
        keep=1,
        tail=["no-blob-reply", "no-blob-result"],
    )
    first, second = request_cost.rebuild(t.save(tmp_path))
    assert [m["role"] for m in first["messages"]] == ["user"]
    assert [m["role"] for m in second["messages"]] == ["user", "assistant", "user"]
    assert second["messages"][1]["content"] == [_tool("t1")]
    assert second["messages"][2]["content"] == [{"type": "tool_result", "tool_use_id": "t1", "content": "file list"}]
    assert second["parent"] == "msg1" and second["unresolved"] == 0 and not second["orphan"]


def test_a_continue_request_follows_previous_message_id_not_the_latest_request(
    tmp_path,
):
    t = _seeded(2)
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "msg1", f"{D1}T10:00:01Z", [_text("a")], write=100)
    t.request(
        "r2",
        f"{D1}T10:00:05Z",
        thread=_continue("msg1"),
        keep=1,
        tail=["no-blob", "u2"],
    )
    t.reply("r2", "msg2", f"{D1}T10:00:06Z", [_text("b")], read=100)
    t.request("r3", f"{D1}T10:00:10Z", thread=_continue("msg1"), keep=1, tail=["u2"])  # an edit of r2
    *_, third = request_cost.rebuild(t.save(tmp_path))
    assert [m["content"] for m in third["messages"]] == [
        _user("question 1"),
        _user("question 2"),
    ]


def test_a_create_request_with_kept_messages_continues_the_last_request_of_its_source(
    tmp_path,
):
    t = _seeded(3)
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "msg1", f"{D1}T10:00:01Z", [_text("a")], write=100)
    t.request(
        "r2",
        f"{D1}T10:00:05Z",
        thread=_continue("msg1"),
        keep=1,
        tail=["no-blob", "u2"],
    )
    t.reply("r2", "msg2", f"{D1}T10:00:06Z", [_text("b")], read=100)
    t.request("r3", f"{D1}T10:00:10Z", thread={"type": "create"}, keep=3, tail=["u3"])
    *_, third = request_cost.rebuild(t.save(tmp_path))
    assert [m["role"] for m in third["messages"]] == [
        "user",
        "assistant",
        "user",
        "user",
    ]
    assert third["messages"][1]["content"] == [_text("a")]
    assert not third["orphan"]


def test_a_request_without_a_thread_field_still_finds_its_parent(tmp_path):
    """Claude Code 2.1.325 wrote no `thread`; and another source's request in between is not the parent."""
    t = _seeded(3)
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"], version="2.1.325")
    t.reply("r1", "msg1", f"{D1}T10:00:01Z", [_text("a")], write=100)
    t.request("x1", f"{D1}T10:00:02Z", tail=["u3"], source="agent", version="2.1.325")
    t.reply("x1", "msgx", f"{D1}T10:00:03Z", [_text("z")], write=50)
    t.request("r2", f"{D1}T10:00:05Z", keep=1, tail=["no-blob", "u2"], version="2.1.325")
    *_, last = request_cost.rebuild(t.save(tmp_path))
    assert [m["content"] for m in last["messages"]] == [
        _user("question 1"),
        [_text("a")],
        _user("question 2"),
    ]


def test_a_request_that_never_got_a_response_is_the_base_of_its_retry(tmp_path):
    t = _seeded(3)
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "msg1", f"{D1}T10:00:01Z", [_tool("t1")], write=100)
    t.result("t1", "ok")
    t.request(
        "r2",
        f"{D1}T10:00:05Z",
        thread=_continue("msg1"),
        keep=1,
        tail=["no-blob-reply", "no-blob-result"],
    )
    t.request("r3", f"{D1}T10:00:20Z", thread={"type": "create"}, keep=3, tail=["u3"])  # the retry
    built = request_cost.rebuild(t.save(tmp_path))
    assert built[1]["reply"] is None
    retry = built[2]
    assert [m["role"] for m in retry["messages"]] == [
        "user",
        "assistant",
        "user",
        "user",
    ]
    assert retry["messages"][2]["content"][0]["tool_use_id"] == "t1"
    assert retry["unresolved"] == 0


def test_a_tail_hash_that_cannot_be_resolved_is_counted_not_guessed(tmp_path):
    t = _seeded()
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1", "no-blob-anywhere"])
    [only] = request_cost.rebuild(t.save(tmp_path))
    assert only["unresolved"] == 1
    assert only["messages"][1] == {"role": "unknown", "content": []}


def test_history_whose_blobs_were_never_written_is_its_own_part_not_spread_over_the_rest(tmp_path):
    """A resumed session's first request lists hashes the transcript has no blob for; the
    tokens the known parts do not explain are that history, and every request still sums to its bill."""
    t = _seeded()
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"] + [f"lost{i}" for i in range(40)])
    t.reply("r1", "m1", f"{D1}T10:00:01Z", [_text("a")], write=10000)
    t.request("r2", f"{D1}T10:00:05Z", thread=_continue("m1"), keep=41, tail=["no-blob", "u1"])
    t.reply("r2", "m2", f"{D1}T10:00:06Z", [_text("b")], read=10000, write=500)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    by = {r["part"]: r["tokens"] for r in data["parts"]}
    assert by[request_cost.UNRESOLVED_PART] > 0.9 * (10000 + 10500)
    assert sum(by.values()) == pytest.approx(20500, abs=len(by))
    assert data["rebuild"]["requests_with_unresolved_history"] == 2
    assert data["rebuild"]["unresolved_tail"] == 40


def test_a_continue_request_with_no_known_parent_is_an_orphan(tmp_path):
    t = _seeded()
    t.request(
        "r1",
        f"{D1}T10:00:00Z",
        thread=_continue("msg-from-another-file"),
        keep=2,
        tail=["u1"],
    )
    [only] = request_cost.rebuild(t.save(tmp_path))
    assert only["orphan"]


# -- charging tokens -------------------------------------------------------------------------


def _folder(tmp_path, *transcripts):
    folder = tmp_path / "t"
    for i, t in enumerate(transcripts):
        t.save(folder, f"s{i}.jsonl")
    return folder


def _two_calls():
    command = "c" * 20
    t = Transcript().shape().blob("u1", "user", _user("q" * 400))
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    # the reply streams in two records; the second carries the final output_tokens
    t.reply(
        "r1",
        "msg1",
        f"{D1}T10:00:01Z",
        [_text("a" * 40), _tool("t1", command)],
        write=1000,
        output=(10, 100),
    )
    t.result("t1", "r" * 100)
    t.request(
        "r2",
        f"{D1}T10:00:05Z",
        thread=_continue("msg1"),
        keep=1,
        tail=["no-blob-reply", "no-blob-result"],
    )
    t.reply(
        "r2",
        "msg2",
        f"{D1}T10:00:06Z",
        [_text("done")],
        read=1000,
        write=500,
        output=(7,),
    )
    return t, command


def test_every_request_sums_to_the_prompt_tokens_that_were_billed(tmp_path):
    t, _ = _two_calls()
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    assert sum(r["tokens"] for r in data["parts"]) == pytest.approx(1000 + 1500, abs=len(data["parts"]))
    assert data["calls"] == {"main": 2, "subagent": 0}


def test_a_reply_is_charged_its_exact_output_tokens_split_by_block_size(tmp_path):
    t, command = _two_calls()
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    by = {r["part"]: r["tokens"] for r in data["parts"]}
    tool_chars = len(json.dumps({"command": command}))
    assert by["assistant text"] == pytest.approx(100 * 40 / (40 + tool_chars), abs=0.5)
    assert by["tool input: Bash"] == pytest.approx(100 * tool_chars / (40 + tool_chars), abs=0.5)
    # the billed output is the largest output_tokens the reply's records carried, not the first
    assert data["usage"]["output"] == 100 + 7


def test_the_price_weighted_share_uses_the_published_weights(tmp_path):
    t, _ = _two_calls()
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    usage = data["usage"]
    assert usage["cache_write_5m"] == 1500 and usage["cache_read"] == 1000
    weights = {
        "input": 1,
        "cache_write_5m": 1.25,
        "cache_write_1h": 2,
        "cache_read": 0.1,
        "output": 5,
    }
    total = sum(usage[k] * w for k, w in weights.items())
    assert data["cost_share"]["cache_write_5m"] == pytest.approx(1500 * 1.25 / total, abs=1e-4)
    assert sum(data["cost_share"].values()) == pytest.approx(1.0, abs=1e-3)


@pytest.mark.parametrize(
    "model, ratio",
    [
        ("claude-opus-5-6", 0.05),
        ("claude-sonnet-5-5-20260901", 0.05),
        ("claude-fable-5-2", 0.025),
        ("claude-opus-4-8", 0.1),
        ("some-unknown-model", 0.1),
    ],
)
def test_a_cache_read_costs_what_its_model_charges(tmp_path, model, ratio):
    t = _seeded().request("r1", f"{D1}T10:00:00Z", tail=["u1"], model=model)
    t.reply("r1", "m1", f"{D1}T10:00:01Z", [_text("a")], read=10000, fresh=1000, output=(0,), model=model)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    read = 10000 * ratio
    assert data["cost_share"]["cache_read"] == pytest.approx(read / (read + 1000), abs=1e-4)
    assert data["cache_read_ratio"] == ratio
    assert f"cache read {ratio:g}," in request_cost.render(data)


def test_the_cache_read_ratio_of_mixed_models_is_weighted_by_their_reads(tmp_path):
    t = _seeded(2)
    for i, (model, read) in enumerate([("claude-opus-5-6", 3000), ("claude-opus-4-8", 1000)], 1):
        t.request(f"r{i}", f"{D1}T10:0{i}:00Z", tail=[f"u{i}"], model=model)
        t.reply(f"r{i}", f"m{i}", f"{D1}T10:0{i}:01Z", [_text("a")], read=read, output=(0,), model=model)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    assert data["cache_read_ratio"] == pytest.approx((3000 * 0.05 + 1000 * 0.1) / 4000, abs=1e-4)


def test_the_rebuild_check_reports_characters_per_billed_token(tmp_path):
    t = Transcript().shape().blob("u1", "user", _user("q" * 60000))
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "msg1", f"{D1}T10:00:01Z", [_text("a")], write=30000)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    ratio = data["rebuild"]["chars_per_token"]
    assert ratio["p10"] == ratio["median"] == ratio["p90"]
    assert 1.9 < ratio["median"] < 2.2  # about 60k characters of text for 30k tokens, plus the shape
    assert data["rebuild"]["orphans"] == 0 and data["rebuild"]["unresolved_tail"] == 0


# -- cache breaks ----------------------------------------------------------------------------


def _chain(second, *, gap=60, read=1000, write=9000):
    """r1 caches 10,000 tokens on a 5m cache; r2 (`second` overrides its fields) reads `read`."""
    t = _seeded(4).shape("s2", system="# Other\nx", tools=("Bash", "Read"))
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1", "u2", "u3"])
    t.reply("r1", "msg1", f"{D1}T10:00:01Z", [_text("a")], write=10000)
    seconds = 1 + gap
    stamp = f"{D1}T{10 + seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}Z"
    options = {
        "thread": _continue("msg1"),
        "keep": 3,
        "tail": ["no-blob", "u4"],
        "shape": "s1",
        "model": "claude-a",
    }
    options.update(second)
    model = options["model"]
    t.request("r2", stamp, **options)
    t.reply("r2", "msg2", stamp, [_text("b")], read=read, write=write, model=model)
    return t


@pytest.mark.parametrize(
    "second, gap, cause",
    [
        ({"shape": "s2"}, 60, "system/tools changed"),
        ({"model": "claude-b"}, 60, "model changed"),
        ({"keep": 1}, 60, "messages rewritten (compact/edit)"),
        ({}, 7200, "idle > 1h (cache expired)"),
        ({}, 600, "idle > 5m on a 5m cache"),
        ({}, 60, "other"),
    ],
)
def test_a_cache_break_is_named_by_its_first_cause(tmp_path, second, gap, cause):
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, _chain(second, gap=gap)))
    [row] = data["cache_breaks"]
    assert (row["group"], row["cause"], row["count"], row["tokens"]) == (
        "main",
        cause,
        1,
        9000,
    )
    assert data["cold_starts"]["main"] == {"calls": 1, "tokens": 10000}


def _writes(data):
    return {(r["group"], r["cause"]): r["tokens"] for r in data["cache_writes"]}


def test_every_written_token_has_one_cause_and_they_sum_to_the_bill(tmp_path):
    folder = _folder(tmp_path, _chain({}, gap=7200, write=9500))
    data = request_cost.report(tmp_path, transcripts=folder)
    assert _writes(data) == {
        ("main", "session start"): 10000,
        ("main", "idle > 1h (cache expired)"): 9000,
        ("main", "new content"): 500,
    }
    assert sum(r["tokens"] for r in data["cache_writes"]) == data["usage"]["cache_write_5m"]


def test_a_break_is_never_charged_more_than_the_call_wrote(tmp_path):
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, _chain({}, gap=7200, write=4000)))
    assert _writes(data)[("main", "idle > 1h (cache expired)")] == 4000
    assert ("main", "new content") not in _writes(data)


def test_a_context_rebuilt_from_a_summary_is_not_a_session_start(tmp_path):
    t = _seeded().blob("sum", "user", _user("This session is being continued from a previous conversation. x"))
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "m1", f"{D1}T10:00:01Z", [_text("a")], write=100)
    t.request("r2", f"{D1}T10:01:00Z", tail=["sum"])
    t.reply("r2", "m2", f"{D1}T10:01:01Z", [_text("b")], write=70)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    assert _writes(data) == {("main", "session start"): 100, ("main", "after compaction"): 70}


def test_output_is_split_by_what_was_written_and_the_rest_is_named(tmp_path):
    t = _seeded().request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "m1", f"{D1}T10:00:01Z", [_text("a" * 222), _tool("t1", "c" * 430)], write=10, output=(1000,))
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    by = {r["part"]: r["tokens"] for r in data["output_parts"]}
    assert by["assistant text"] == pytest.approx(222 / CHARS_PER_TOKEN, abs=1)
    assert by["tool input: Bash"] == pytest.approx(len(json.dumps({"command": "c" * 430})) / CHARS_PER_TOKEN, abs=1)
    assert by[request_cost.UNSEEN_OUTPUT] == pytest.approx(1000 - sum(
        v for k, v in by.items() if k != request_cost.UNSEEN_OUTPUT), abs=1)
    assert sum(by.values()) == pytest.approx(data["usage"]["output"], abs=2)


def test_visible_output_never_exceeds_the_billed_output(tmp_path):
    t = _seeded().request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "m1", f"{D1}T10:00:01Z", [_text("a" * 9000)], write=10, output=(100,))
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    assert [(r["part"], r["tokens"]) for r in data["output_parts"]] == [("assistant text", 100)]


def test_a_small_miss_is_not_a_cache_break(tmp_path):
    data = request_cost.report(
        tmp_path,
        transcripts=_folder(tmp_path, _chain({"shape": "s2"}, read=9500, write=500)),
    )
    assert data["cache_breaks"] == []


# -- groups, windows, compare -----------------------------------------------------------------


def test_a_subagent_is_a_request_whose_source_is_not_sdk(tmp_path):
    main = (
        _seeded()
        .request("r1", f"{D1}T10:00:00Z", tail=["u1"])
        .reply("r1", "m1", f"{D1}T10:00:01Z", [_text("a")], write=10)
    )
    side = _seeded().request("r2", f"{D1}T10:00:00Z", tail=["u1"], source="agent")
    side.reply("r2", "m2", f"{D1}T10:00:01Z", [_text("a")], write=10)
    deep = _seeded().request("r3", f"{D1}T10:00:00Z", tail=["u1"], source="agent:explore")
    deep.reply("r3", "m3", f"{D1}T10:00:01Z", [_text("a")], write=10)
    folder = tmp_path / "t"
    main.save(folder, "main.jsonl")
    side.save(folder, "side.jsonl")
    deep.save(folder / "main" / "subagents", "agent-1.jsonl")
    data = request_cost.report(tmp_path, transcripts=folder)
    assert data["calls"] == {"main": 1, "subagent": 2} and data["files"] == 3


def _day(day, system_chars, *, calls=2, read=1000):
    t = Transcript().shape("s", system="# Role\n" + "s" * system_chars).blob("u1", "user", _user("q" * 200))
    for i in range(calls):
        t.request(f"{day}r{i}", f"{day}T10:0{i}:00Z", tail=["u1"], shape="s")
        t.reply(f"{day}r{i}", f"{day}m{i}", f"{day}T10:0{i}:01Z", [_text("a")], read=read)
    return t


def test_compare_splits_the_window_and_shows_tokens_per_call(tmp_path):
    folder = _folder(tmp_path, _day(D1, 4000, read=1000), _day(D2, 800, read=400))
    data = request_cost.report(tmp_path, transcripts=folder, since="2020-01-01", compare=D2)
    cmp = data["compare"]
    assert (cmp["date"], cmp["before"]["calls"], cmp["after"]["calls"]) == (D2, 2, 2)
    assert (
        cmp["before"]["prompt_tokens_per_call"],
        cmp["after"]["prompt_tokens_per_call"],
    ) == (1000, 400)
    [role] = [r for r in cmp["parts"] if r["part"] == "system: Role"]
    assert role["before"] > role["after"] > 0
    assert role["delta"] == pytest.approx(role["after"] - role["before"], abs=0.11)
    assert data["calls"]["main"] == 4  # the whole window stays in the main table


def test_the_window_is_since_until_by_the_requests_own_day(tmp_path):
    folder = _folder(tmp_path, _day(D1, 100), _day(D2, 100), _day(D3, 100))
    data = request_cost.report(tmp_path, transcripts=folder, since=D2, until=D2)
    assert data["calls"] == {"main": 2, "subagent": 0}


# -- output ----------------------------------------------------------------------------------


def test_the_json_carries_every_section_and_says_what_each_number_is(tmp_path):
    t, _ = _two_calls()
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    assert set(data) == {
        "cache_read_ratio",
        "transcripts",
        "since",
        "until",
        "files",
        "calls",
        "rebuild",
        "usage",
        "cost_share",
        "parts",
        "system_prompt",
        "hook_lines",
        "tools",
        "cache_breaks",
        "cache_writes",
        "cold_starts",
        "compare",
        "output_parts",
        "provenance",
    }
    assert data["compare"] is None and data["parts"][0].keys() == {
        "part",
        "tokens",
        "share",
        "tokens_per_call",
    }
    assert set(data["tools"]) == {"distinct_shapes", "definitions"}
    assert data["tools"]["definitions"][0].keys() == {
        "name",
        "chars",
        "calls_carried",
        "times_used",
        "share",
    }
    assert set(data["provenance"].values()) <= {honest.MEASURED, honest.DERIVED}
    json.dumps(data)


def test_the_text_has_every_section(tmp_path):
    t, _ = _two_calls()
    text = request_cost.render(request_cost.report(tmp_path, transcripts=_folder(tmp_path, t)))
    for heading in (
        "rebuild check",
        "calls: main=2 subagent=0",
        "price-weighted share",
        "parts, by share",
        "system prompt, by heading",
        "hook output and other user text",
        "tool definitions",
        "cache breaks",
        "cache writes, by cause",
        "output, by what",
        "cold starts",
    ):
        assert heading in text


def test_tool_definitions_count_the_calls_that_carried_them_and_the_uses(tmp_path):
    t = _seeded().shape("s1", tools=("Bash", "Read"))
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "m1", f"{D1}T10:00:01Z", [_tool("t1")], write=100)
    t.result("t1", "ok")
    t.request(
        "r2",
        f"{D1}T10:00:05Z",
        thread=_continue("m1"),
        keep=1,
        tail=["no-blob", "no-blob2"],
    )
    t.reply("r2", "m2", f"{D1}T10:00:06Z", [_text("done")], read=100)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    rows = {r["name"]: r for r in data["tools"]["definitions"]}
    assert (rows["Bash"]["calls_carried"], rows["Bash"]["times_used"]) == (2, 1)
    assert (rows["Read"]["calls_carried"], rows["Read"]["times_used"]) == (2, 0)
    assert sum(r["share"] for r in rows.values()) == pytest.approx(1.0, abs=1e-3)


def test_the_hook_output_is_listed_by_its_first_line(tmp_path):
    hook = "PostToolUse:Bash hook additional context: EOS: 3 notes 12\nmore text\n" "Stop hook feedback: " + "b" * 80
    t = Transcript().shape().blob("u1", "user", _user(hook))
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "m1", f"{D1}T10:00:01Z", [_text("a")], write=1000)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    lines = [r["line"] for r in data["hook_lines"]]
    assert "PostToolUse:Bash hook additional context: EOS: # notes ##" in lines
    assert all(len(line) <= 60 for line in lines if "hook" in line)


def test_a_first_message_is_split_into_the_harness_sections_it_carries(tmp_path):
    # Claude Code (SDK) sends the skill list, the agent list, the environment and the skills
    # re-attached after a compaction in one user text block next to the SessionStart output.
    hook = (
        "SessionStart hook additional context: <EXTREMELY_IMPORTANT>\n"
        + "h" * 300
        + "\n</EXTREMELY_IMPORTANT>"
    )
    reattached = (
        "The following skills were invoked EARLIER in this session.\n# Some Skill\n"
        + "r" * 2000
    )
    listing = (
        "The following skills are available for use with the Skill tool:\n\n- a: "
        + "s" * 1000
    )
    agents = "Available agent types for the Agent tool:\n- x: " + "g" * 500
    environment = (
        "# Environment\nYou have been invoked in the following environment:\n"
        + "e" * 400
    )
    text = "\n\n".join([reattached, listing, agents, environment, hook])
    t = Transcript().shape().blob("u1", "user", _user(text))
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1"])
    t.reply("r1", "m1", f"{D1}T10:00:01Z", [_text("a")], write=10000)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    by = {r["part"]: r["tokens"] for r in data["parts"]}
    hook_part = by["user text: hook output"]
    assert by["user text: skill listing"] == pytest.approx(
        hook_part * len(listing) / len(hook), rel=0.05
    )
    assert by["user text: agent and deferred tool lists"] > hook_part
    assert by["user text: environment"] > hook_part
    assert (
        by["user text: skill body (re-attached after compaction)"]
        > by["user text: skill listing"]
    )
    [line] = [r for r in data["hook_lines"] if r["line"].startswith("SessionStart")]
    assert line["tokens"] == pytest.approx(hook_part, rel=0.01)


SECRET = "sk-live-SECRET-9f8e7d"


def test_nothing_of_a_message_is_printed(tmp_path):
    hook = (
        "PostToolUse:Bash hook additional context: EOS: short line\n" + f"second line {SECRET}\n"
        "Stop hook feedback: " + "b" * 60 + SECRET
    )
    t = Transcript().shape("s1", system=f"# Role\nthe key is {SECRET}")
    t.blob("u1", "user", _user(f"please use {SECRET}"))
    t.blob("u2", "user", _user(hook))
    t.request("r1", f"{D1}T10:00:00Z", tail=["u1", "u2"])
    t.reply(
        "r1",
        "m1",
        f"{D1}T10:00:01Z",
        [_text(f"I will use {SECRET}"), _tool("t1", f"echo {SECRET}")],
        write=1000,
    )
    t.result("t1", f"output {SECRET}")
    t.request(
        "r2",
        f"{D1}T10:00:05Z",
        thread=_continue("m1"),
        keep=2,
        tail=["no-blob", "no-blob2"],
    )
    t.reply("r2", "m2", f"{D1}T10:00:06Z", [_text("done")], read=1000)
    data = request_cost.report(tmp_path, transcripts=_folder(tmp_path, t))
    assert SECRET not in json.dumps(data) and SECRET not in request_cost.render(data)
    assert "PostToolUse:Bash hook additional context: EOS: short line" in request_cost.render(data)


def test_a_missing_folder_is_said_not_crashed_on(tmp_path):
    data = request_cost.report(tmp_path, transcripts=tmp_path / "nowhere")
    assert data["files"] == 0 and data["calls"] == {"main": 0, "subagent": 0}
    assert "No api-request records" in request_cost.render(data)


# -- the command -----------------------------------------------------------------------------


def _eos(*args):
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    return subprocess.run(
        [sys.executable, str(REPO / "core" / "eos.py"), "cost", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_eos_cost_requests_prints_the_report(tmp_path):
    t, _ = _two_calls()
    folder = _folder(tmp_path, t)
    done = _eos("--requests", str(tmp_path), "--transcripts", str(folder), "--format", "json")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["calls"]["main"] == 2
    done = _eos("--requests", str(tmp_path), "--transcripts", str(folder), "--compare", D1)
    assert done.returncode == 0 and "compare" in done.stdout


def test_eos_cost_requests_refuses_a_date_that_is_not_a_date(tmp_path):
    done = _eos("--requests", str(tmp_path), "--since", "yesterday")
    assert done.returncode == 2 and "YYYY-MM-DD" in done.stderr
