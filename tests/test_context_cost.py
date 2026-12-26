"""`eos cost --context` (2.x roadmap C7): what a project's sessions keep re-reading, by source.

Each item that enters a main session is charged tokens x the model calls it stays
for (until a compaction or the end); the total plus the first call's context is
checked against the cache reads the transcript recorded.
"""
import json

from core import context_cost


def _session(path, events):
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


def _assistant(mid, ctx, content=()):
    return {"type": "assistant", "timestamp": "2026-09-20T10:00:00Z",
            "message": {"id": mid, "usage": {"input_tokens": 0, "cache_creation_input_tokens": 0,
                                             "cache_read_input_tokens": ctx}, "content": list(content)}}


def test_resident_cost_is_charged_by_source_until_a_compaction(tmp_path):
    folder = tmp_path / "transcripts"
    folder.mkdir()
    big = "x" * 2220                                   # 1,000 tokens at 2.22 chars/token
    _session(folder / "s1.jsonl", [
        _assistant("m1", 1000, [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a"}}]),
        {"type": "user", "timestamp": "2026-09-20T10:00:01Z",
         "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": big}]}},
        _assistant("m2", 2000), _assistant("m3", 2000),
        {"type": "system", "subtype": "compact_boundary", "timestamp": "2026-09-20T10:00:02Z"},
        _assistant("m4", 1000),
    ])
    report = context_cost.report(tmp_path, transcripts=folder, since="2026-09-01")
    assert report["sessions"] == 1 and report["calls"] == 4
    [row] = [r for r in report["sources"] if r["source"] == "tool: Read"]
    assert row["resident_tokens"] == 2000                # entered after call 1, read by calls 2 and 3
    assert report["cache_reads"] == 6000


def test_the_transcript_folder_follows_the_harness_naming(tmp_path):
    assert context_cost.transcripts_dir("/Volumes/Disk/work/my.proj").name == "-Volumes-Disk-work-my-proj"


def test_an_unreadable_line_or_file_does_not_stop_the_report(tmp_path):
    folder = tmp_path / "t"
    folder.mkdir()
    (folder / "bad.jsonl").write_text('[1, 2]\n"a string"\nnot json\n', encoding="utf-8")
    _session(folder / "good.jsonl", [_assistant("m1", 10), _assistant("m2", 10)])
    assert context_cost.report(tmp_path, transcripts=folder)["sessions"] == 1


def test_an_image_is_charged_what_the_model_pays_not_its_base64_length(tmp_path):
    """Measured on the host: one screenshot's 592k base64 characters made a session
    'explain' 182% of its cache reads."""
    folder = tmp_path / "t"
    folder.mkdir()
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 500_000}}
    _session(folder / "s.jsonl", [
        _assistant("m1", 1000, [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.png"}}]),
        {"type": "user", "timestamp": "2026-09-20T10:00:01Z",
         "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                  "content": [image, {"type": "text", "text": "x" * 222}]}]}},
        _assistant("m2", 2700),
    ])
    [row] = [r for r in context_cost.report(tmp_path, transcripts=folder)["sources"] if r["source"] == "tool: Read"]
    assert row["entered_tokens"] == context_cost.IMAGE_TOKENS + 100


def _hook_item(event, tokens, kind="hook_success"):
    text = "x" * round(tokens * context_cost.CHARS_PER_TOKEN)
    return {"type": "attachment", "timestamp": "2026-09-20T10:00:00Z",
            "attachment": {"type": kind, "hookEvent": event, "content": text}}


def test_median_entered_tokens_is_per_session_not_a_flat_average(tmp_path):
    """Two sessions carry `hook: UserPromptSubmit`, 1,000 and 3,000 tokens: the
    median (1,000 and 3,000 -> 2,000) is what a baseline comparison needs, not
    entered_tokens / sessions (which would give 2,000 here too by coincidence --
    a third, uneven session must show the difference)."""
    folder = tmp_path / "t"
    folder.mkdir()
    _session(folder / "s1.jsonl", [_assistant("m1", 10), _hook_item("UserPromptSubmit", 1000), _assistant("m2", 10)])
    _session(folder / "s2.jsonl", [_assistant("m1", 10), _hook_item("UserPromptSubmit", 3000), _assistant("m2", 10)])
    _session(folder / "s3.jsonl", [_assistant("m1", 10), _hook_item("UserPromptSubmit", 5000), _assistant("m2", 10)])
    report = context_cost.report(tmp_path, transcripts=folder, since="2026-09-01")
    [row] = [r for r in report["sources"] if r["source"] == "hook: UserPromptSubmit"]
    assert row["sessions_with_source"] == 3
    assert row["median_entered_tokens"] == 3000


def test_a_mapped_source_carries_a_baseline_comparison(tmp_path):
    folder = tmp_path / "t"
    folder.mkdir()
    for i in range(context_cost.BASELINE_MIN_SESSIONS):
        _session(folder / f"s{i}.jsonl",
                [_assistant("m1", 10), _hook_item("UserPromptSubmit", 1000), _assistant("m2", 10)])
    report = context_cost.report(tmp_path, transcripts=folder, since="2026-09-01")
    [row] = [r for r in report["sources"] if r["source"] == "hook: UserPromptSubmit"]
    assert row["baseline"] is not None
    assert row["baseline"]["current_median_tokens"] == 1000
    assert row["baseline"]["saved"] is not None
    assert row["baseline"]["provenance"] == "derived"


def test_below_the_minimum_sample_no_confident_percentage_is_printed(tmp_path):
    """A single session's own number is not "N% saved" -- that claims a
    reliability one session cannot back. median_entered_tokens still shows;
    `saved` stays None until BASELINE_MIN_SESSIONS is reached."""
    folder = tmp_path / "t"
    folder.mkdir()
    _session(folder / "s1.jsonl", [_assistant("m1", 10), _hook_item("UserPromptSubmit", 1000), _assistant("m2", 10)])
    report = context_cost.report(tmp_path, transcripts=folder, since="2026-09-01")
    [row] = [r for r in report["sources"] if r["source"] == "hook: UserPromptSubmit"]
    assert row["median_entered_tokens"] == 1000
    assert row["baseline"] is not None
    assert row["baseline"]["saved"] is None
    assert "too few sessions" in row["baseline"]["note"]
    assert "vs baseline" not in context_cost.render(report)


def test_an_unmapped_source_carries_no_baseline(tmp_path):
    folder = tmp_path / "t"
    folder.mkdir()
    _session(folder / "s1.jsonl", [
        _assistant("m1", 1000, [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a"}}]),
        {"type": "user", "timestamp": "2026-09-20T10:00:01Z",
         "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x" * 2220}]}},
        _assistant("m2", 2000),
    ])
    report = context_cost.report(tmp_path, transcripts=folder, since="2026-09-01")
    [row] = [r for r in report["sources"] if r["source"] == "tool: Read"]
    assert row["baseline"] is None


def test_render_prints_the_saved_vs_baseline_line(tmp_path):
    folder = tmp_path / "t"
    folder.mkdir()
    for i in range(context_cost.BASELINE_MIN_SESSIONS):
        _session(folder / f"s{i}.jsonl",
                [_assistant("m1", 10), _hook_item("UserPromptSubmit", 1000), _assistant("m2", 10)])
    report = context_cost.report(tmp_path, transcripts=folder, since="2026-09-01")
    text = context_cost.render(report)
    assert "vs baseline" in text


def test_a_table_that_explains_more_than_the_reads_says_it_over_counts():
    data = {"sessions": 1, "calls": 2, "since": None, "cache_reads": 1000, "base_tokens": 600,
            "explained": 1.2, "transcripts": "t", "sources": [
                {"source": "tool: Read", "resident_tokens": 600, "entered_tokens": 300, "share": 0.5}]}
    assert "over-counts" in context_cost.render(data)
    assert "over-counts" not in context_cost.render({**data, "explained": 0.97})


def _started_in(cwd, mid, *later):
    events = [{"type": "user", "timestamp": "2026-10-20T10:00:00Z", "cwd": cwd, "message": {"content": "go"}},
              _assistant(mid + "a", 10), _assistant(mid + "b", 10)]
    return events + [{"type": "user", "timestamp": "2026-10-20T10:00:05Z", "cwd": w, "message": {"content": "x"}}
                     for w in later]


def test_project_sessions_are_chosen_by_cwd_not_by_the_lossy_folder_name(tmp_path, monkeypatch):
    """`app/x` and `app-x` share the harness's folder prefix; only the session's
    first cwd tells a subdirectory or worktree of the project from a sibling."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = (tmp_path / "work" / "app")
    (root / "sub").mkdir(parents=True)
    root = root.resolve()
    own = context_cost.transcripts_dir(root)
    for folder, cwd in ((own, str(root)), (context_cost.transcripts_dir(root / "sub"), str(root / "sub")),
                        (context_cost.transcripts_dir(str(root) + "-old"), str(root) + "-old")):
        folder.mkdir(parents=True)
        _session(folder / "s.jsonl", _started_in(cwd, folder.name))
    found = context_cost.session_files(root)
    assert sorted(p.parent.name for p in found) == sorted([own.name, own.name + "-sub"])
    assert context_cost.report(root)["sessions"] == 2


def test_a_session_started_above_the_project_is_named_not_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = (tmp_path / "work" / "app")
    root.mkdir(parents=True)
    root = root.resolve()
    above = context_cost.transcripts_dir(root.parent)
    above.mkdir(parents=True)
    _session(above / "in.jsonl", _started_in(str(root.parent), "i", str(root)))
    _session(above / "elsewhere.jsonl", _started_in(str(root.parent), "e", str(root) + "-old"))
    data = context_cost.report(root)
    assert data["sessions"] == 0 and data["outside_sessions"] == 1
    assert "1 session(s) started in a folder above this project" in context_cost.render(data)
    assert context_cost.report(root, since="2026-11-01")["outside_sessions"] == 0
    assert context_cost.report(root, transcripts=above)["outside_sessions"] is None
