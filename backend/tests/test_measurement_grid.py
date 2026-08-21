"""The nuance grid's expectation evaluator: every matcher of prompts.json's
declared grammar, and the loud failures a typo in that data file must produce
instead of a silently passing case.
"""
from collections import Counter

import pytest

from app.services.planner import PlanDecision, PlanFlags, ScopedValues
from scripts.measurement.grid import Case, GridError, load_cases, mismatches, validate


def _decision(action: str = "recommend", **flags) -> PlanDecision:
    return PlanDecision(action=action, flags=PlanFlags(**flags))


def _expect(path: str, matcher: dict) -> dict:
    return {"action": "recommend", "flags": {path: matcher}}


# --- matchers -----------------------------------------------------------------


def test_action_mismatch_is_reported():
    problems = mismatches(_decision(action="chitchat"), {"action": "recommend"})
    assert len(problems) == 1
    assert "chitchat" in problems[0]


def test_no_flags_passes_only_when_every_flag_is_inactive():
    expect = {"action": "recommend", "no_flags": True}
    assert mismatches(_decision(), expect) == []

    problems = mismatches(
        _decision(wants_novelty=True, genres_wanted=ScopedValues(values=["jazz"])), expect
    )
    assert "genres_wanted" in problems[0]
    assert "wants_novelty" in problems[0]


def test_contains_is_a_case_insensitive_substring():
    expect = _expect("similar_to_artists", {"contains": "radiohead"})
    assert mismatches(_decision(similar_to_artists=["Radiohead"]), expect) == []
    assert mismatches(_decision(similar_to_artists=["Portishead"]), expect)


def test_contains_any_passes_on_either_needle():
    expect = _expect("similar_to_artists", {"contains_any": ["chico science", "nação zumbi"]})
    assert mismatches(_decision(similar_to_artists=["Nação Zumbi"]), expect) == []
    assert mismatches(_decision(similar_to_artists=["Los Hermanos"]), expect)


def test_contains_title_reads_the_song_dicts():
    expect = _expect("similar_to_songs", {"contains_title": "bohemian"})
    hit = [{"artist": "Queen", "title": "Bohemian Rhapsody"}]
    miss = [{"artist": "Queen", "title": "Radio Ga Ga"}]
    assert mismatches(_decision(similar_to_songs=hit), expect) == []
    assert mismatches(_decision(similar_to_songs=miss), expect)


def test_empty_requires_an_inactive_list():
    expect = _expect("exclude_genres", {"empty": True})
    assert mismatches(_decision(), expect) == []
    assert mismatches(_decision(exclude_genres=["sad"]), expect)


def test_equals_is_exact_scalar_equality():
    expect = _expect("genres_wanted.exclusive", {"equals": True})
    assert mismatches(_decision(genres_wanted=ScopedValues(["jazz"], exclusive=True)), expect) == []
    assert mismatches(_decision(genres_wanted=ScopedValues(["jazz"])), expect)


def test_every_unsatisfied_matcher_is_reported_not_just_the_first():
    expect = {
        "action": "chitchat",
        "flags": {
            "genres_wanted.values": {"contains": "jazz"},
            "exclude_artists": {"contains": "coldplay"},
        },
    }
    assert len(mismatches(_decision(), expect)) == 3


def test_any_of_passes_when_either_alternative_does():
    """The contradictory prompts have two correct planner endpoints: caught by
    the planner as ask_followup, or extracted as conflicting flags for §6.1."""
    expect = {
        "any_of": [
            {"action": "ask_followup"},
            {
                "action": "recommend",
                "flags": {
                    "more_by_artist": {"contains": "beatles"},
                    "exclude_artists": {"contains": "beatles"},
                },
            },
        ]
    }
    assert mismatches(_decision(action="ask_followup"), expect) == []
    assert mismatches(
        _decision(more_by_artist="The Beatles", exclude_artists=["the beatles"]), expect
    ) == []

    # A recommend that misses one conflicting flag would slip a broken turn
    # through §6.1 — every alternative's failure is reported, labeled.
    problems = mismatches(_decision(more_by_artist="The Beatles"), expect)
    assert problems
    assert any(problem.startswith("alternative 1:") for problem in problems)
    assert any(problem.startswith("alternative 2:") for problem in problems)


@pytest.mark.parametrize(
    "expect",
    [
        {"any_of": [{"action": "recommend"}], "action": "recommend"},
        {"any_of": []},
        {"any_of": {"action": "recommend"}},
    ],
    ids=["mixed_with_other_keys", "empty", "not_a_list"],
)
def test_a_malformed_any_of_raises(expect):
    with pytest.raises(GridError, match="any_of"):
        mismatches(_decision(), expect)


# --- a malformed data file is loud --------------------------------------------


@pytest.mark.parametrize(
    "expect, message",
    [
        (_expect("similar_to_artists", {"contain": "radiohead"}), "unknown matcher"),
        (_expect("similar_to_artist", {"contains": "radiohead"}), "unknown flag path"),
        (_expect("genres_wanted.value", {"contains": "jazz"}), "unknown flag path"),
        (_expect("genres_wanted.values.first", {"contains": "jazz"}), "unknown flag path"),
        ({"action": "recommend", "flag": {}}, "unknown expect key"),
        ({"no_flags": True}, "no 'action'"),
    ],
    ids=["matcher", "flag", "nested_flag", "past_the_leaf", "expect_key", "no_action"],
)
def test_a_typo_in_the_data_file_raises_instead_of_scoring(expect, message):
    with pytest.raises(GridError, match=message):
        mismatches(_decision(), expect)


def test_validate_rejects_a_bad_case_before_any_provider_call_is_spent():
    with pytest.raises(GridError):
        validate([Case("typo", "prompt", _expect("wants_novelty", {"is": True}))])


# --- the shipped grid ----------------------------------------------------------


def test_the_shipped_grid_loads_and_every_expect_block_is_sound():
    """prompts.json is the source of truth for every consumer, so its flag
    paths have to keep matching PlanFlags."""
    cases = load_cases()
    groups = Counter(case.group for case in cases)
    assert groups == {"grid": 16, "contradictory": 4}
    assert len({case.tag for case in cases}) == len(cases)
    validate(cases)
