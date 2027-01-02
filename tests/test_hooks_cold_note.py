"""The first prompt after the prompt cache expired: `eos hook cold-due` says whether
the session continues from a note, and `compact-card` builds the card around it."""

import datetime
import json

import pytest

from core import hooks
from tests.test_hooks_step_compact import (  # noqa: F401 - fixtures
    _hooks_config,
    project,
    session,
)

COLD = "cold_note_tokens = 100000\n"
HOUR = 3600


def _answer(age, tokens=120_000, **fields):
    at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=age)
    message = {
        "model": "claude-opus-5-6",
        "content": [{"type": "text", "text": "Done."}],
        "usage": {
            "input_tokens": 0,
            "cache_read_input_tokens": tokens,
            "cache_creation_input_tokens": 0,
            **fields.pop("usage", {}),
        },
    }
    message.update(fields.pop("message", {}))
    return {
        "type": "assistant",
        "timestamp": at.isoformat().replace("+00:00", "Z"),
        "message": message,
        **fields,
    }


TYPED = {"type": "user", "message": {"role": "user", "content": "fix the order flow"}}
BOUNDARY = {"type": "system", "subtype": "compact_boundary"}


def _resume(project, session, *records):
    path = project.parent / "old.jsonl"
    lines = [json.dumps(record, separators=(",", ":")) + "\n" for record in records]
    path.write_text("".join(lines), encoding="utf-8")
    session.hook("session-start", source="resume", transcript_path=str(path))
    return path


def test_a_large_cold_session_is_due_with_the_prompt_for_the_note(project, session):
    _hooks_config(project, COLD)
    _resume(project, session, TYPED, _answer(HOUR + 60))
    due = json.loads(session.hook("cold-due"))
    assert due == {
        "instructions": hooks.COLD_INSTRUCTIONS,
        "prompt": hooks.COLD_PROMPT,
    }


def test_not_due_while_the_cache_is_warm(project, session):
    # Not a parameter: those are built at collection, minutes before a slow run gets here.
    _hooks_config(project, COLD)
    _resume(project, session, TYPED, _answer(HOUR - 60))
    assert session.hook("cold-due") == ""


@pytest.mark.parametrize(
    "records",
    [
        pytest.param([TYPED, _answer(2 * HOUR, tokens=90_000)], id="small"),
        pytest.param([TYPED, _answer(2 * HOUR), BOUNDARY], id="compacted while idle"),
        pytest.param(
            [
                TYPED,
                _answer(
                    2 * HOUR,
                    usage={"cache_creation": {"ephemeral_5m_input_tokens": 9}},
                ),
            ],
            id="a 5 minute cache",
        ),
        pytest.param([TYPED], id="nothing was answered"),
        pytest.param([], id="empty"),
    ],
)
def test_not_due(project, session, records):
    _hooks_config(project, COLD)
    _resume(project, session, *records)
    assert session.hook("cold-due") == ""


@pytest.mark.parametrize(
    "later",
    [
        pytest.param({"isSidechain": True}, id="a subagent's answer"),
        pytest.param({"message": {"model": "<synthetic>"}}, id="an error notice"),
    ],
)
def test_only_a_main_thread_answer_warms_the_cache(project, session, later):
    _hooks_config(project, COLD)
    _resume(project, session, TYPED, _answer(2 * HOUR), _answer(60, tokens=9, **later))
    assert session.hook("cold-due") != ""


def test_off_by_default(project, session):
    _resume(project, session, TYPED, _answer(2 * HOUR))
    assert session.hook("cold-due") == ""
    assert not [line for line in hooks._state("s1") if "session_transcript" in line]


def test_never_for_a_subagent_or_an_unknown_session(project, session):
    _hooks_config(project, COLD)
    _resume(project, session, TYPED, _answer(2 * HOUR))
    assert session.hook("cold-due", agent_id="a1") == ""
    assert session.hook("cold-due", session_id="never-seen") == ""


def test_the_card_holds_the_note_and_what_the_user_typed(project, session):
    _hooks_config(project, COLD)
    path = _resume(project, session, TYPED, _answer(2 * HOUR))
    session.hook("cold-due")
    card = session.hook(
        "compact-card", compact_summary="THE NOTE", last_assistant_message="Done."
    )
    assert card.startswith("EOS compaction card.")
    assert str(path) in card
    for part in ("fix the order flow", "THE NOTE", "Done."):
        assert part in card


def test_a_card_is_not_made_without_a_request(project, session):
    _hooks_config(project, COLD)
    _resume(project, session, TYPED, _answer(60))
    session.hook("cold-due")
    assert session.hook("compact-card", compact_summary="THE NOTE") == ""


def test_the_empty_summary_of_the_note_counts_nothing_as_missing(project, session):
    """The harness runs no summariser here, so `post-compact` carries no summary."""
    _hooks_config(project, COLD)
    _resume(project, session, TYPED, _answer(2 * HOUR))
    hooks._note_state("s1", compact_expect=["x-old-run"])
    session.hook("cold-due")
    session.hook("post-compact", trigger="manual", compact_summary="")
    state = hooks._state("s1")
    assert {"compact_done": True} in state
    assert state[-1]["missing"] == []
