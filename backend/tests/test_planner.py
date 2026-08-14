"""parse_plan coercion and the plan() failure policy (spec §3.1). parse_plan
is pure — no LLM, no db; plan() is exercised with a stubbed provider over the
test session. Conflict validation moved to test_constraint_builder.py."""
import json

import pytest

from app.services import planner
from app.services.memory_service import MemoryService
from app.services.planner import ScopedValues, parse_plan


def _payload(**overrides) -> str:
    """A full valid planner payload; overrides patch top-level or flag fields."""
    flags = {
        "similar_to_artists": [],
        "similar_to_songs": [],
        "more_by_artist": None,
        "exclude_artists": [],
        "exclude_genres": [],
        "genres_wanted": {"values": [], "exclusive": False},
        "countries": {"values": [], "exclusive": False},
        "wants_novelty": False,
        "wants_fresh": False,
    }
    data = {
        "action": "recommend",
        "followup_question": None,
        "feedback_summary": None,
        "flags": flags,
    }
    for key, value in overrides.items():
        target = flags if key in flags else data
        target[key] = value
    return json.dumps(data)


# -- parse_plan ------------------------------------------------------------

def test_parse_valid_full_payload():
    raw = _payload(
        similar_to_artists=["Radiohead"],
        similar_to_songs=[{"artist": "Queen", "title": "Bohemian Rhapsody"}],
        exclude_artists=["Coldplay"],
        exclude_genres=["rap"],
        genres_wanted={"values": ["jazz"], "exclusive": True},
        countries={"values": ["Japan"], "exclusive": False},
        wants_novelty=True,
        wants_fresh=True,
    )
    d = parse_plan(raw)
    assert d.action == "recommend"
    assert d.flags.similar_to_artists == ["Radiohead"]
    assert d.flags.similar_to_songs == [{"artist": "Queen", "title": "Bohemian Rhapsody"}]
    assert d.flags.exclude_artists == ["Coldplay"]
    assert d.flags.exclude_genres == ["rap"]
    assert d.flags.genres_wanted == ScopedValues(values=["jazz"], exclusive=True)
    assert d.flags.countries == ScopedValues(values=["Japan"], exclusive=False)
    assert d.flags.wants_novelty and d.flags.wants_fresh
    assert d.fallback_reason is None


def test_parse_tolerates_prose_around_json():
    raw = "Here is the plan:\n```json\n" + _payload() + "\n```"
    assert parse_plan(raw).action == "recommend"


def test_over_limit_lists_keep_the_head():
    d = parse_plan(_payload(similar_to_artists=["A", "B", "C", "D", "E"]))
    assert d.flags.similar_to_artists == ["A", "B", "C"]


def test_exclusive_with_empty_values_is_inactive():
    d = parse_plan(_payload(genres_wanted={"values": [], "exclusive": True}))
    assert d.flags.genres_wanted == ScopedValues(values=[], exclusive=False)


def test_song_entries_without_title_are_dropped():
    d = parse_plan(_payload(similar_to_songs=[{"artist": "X", "title": ""}, {"artist": "Y"}]))
    assert d.flags.similar_to_songs == []


@pytest.mark.parametrize("raw", [
    "not json at all",
    "{\"action\": \"dance\"}",  # unknown action
    json.dumps({"flags": {}}),  # no action at all
    json.dumps({"action": "recommend"}),  # no flags object
    json.dumps({"action": "recommend", "flags": []}),  # flags not an object
    _payload(action="ask_followup"),  # missing followup_question
    _payload(action="update_profile"),  # missing feedback_summary
    json.dumps({"action": ["recommend"], "flags": {}}),  # unhashable action (list)
])
def test_unusable_output_raises_for_the_retry_path(raw):
    with pytest.raises(ValueError):
        parse_plan(raw)


# -- plan() failure policy -------------------------------------------------

async def test_missing_provider_falls_back_to_provider_error(db, monkeypatch):
    """A misconfigured/keyless role raises from get_llm_for_role — it must
    classify as an outage (apology), not escape as an error (spec §3.1)."""
    def unavailable(role):
        raise ValueError(f"Unknown LLM provider '' for role {role!r}")

    monkeypatch.setattr(planner, "get_llm_for_role", unavailable)

    decision = await planner.plan("plan-session", "me recomenda algo", db)

    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"
    # Roll back before re-querying: this discards anything left in an open,
    # uncommitted transaction but leaves already-committed rows untouched.
    # If planner.plan()'s `await db.commit()` for the user message were
    # removed, the row would vanish here and the assertion below would fail
    # — a same-session re-query without the rollback would pass either way.
    await db.rollback()
    recent = await MemoryService(db).get_recent_messages("plan-session")
    assert [(m.role, m.content) for m in recent] == [("user", "me recomenda algo")]
