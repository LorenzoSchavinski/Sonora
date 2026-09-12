"""The nuance grid's expectation evaluator: every matcher of prompts.json's
declared grammar, and the loud failures a typo in that data file must produce
instead of a silently passing case.
"""
from collections import Counter

import pytest

from app.services.planner import PlanDecision, PlanFlags
from scripts.measurement.grid import GridError, load_cases, mismatches, validate


def _decision(action: str = "recommend", **flags) -> PlanDecision:
    return PlanDecision(action=action, flags=PlanFlags(**flags))


def _expect(path: str, matcher: dict) -> dict:
    return {"action": "recommend", "flags": {path: matcher}}


# --- matchers -----------------------------------------------------------------


@pytest.mark.parametrize(
    "decision, expect, ok",
    [
        (
            _decision(similar_to_artists=["Radiohead"]),
            _expect("similar_to_artists", {"contains": "radiohead"}),
            True,
        ),
        (
            _decision(similar_to_artists=["Portishead"]),
            _expect("similar_to_artists", {"contains": "radiohead"}),
            False,
        ),
        (
            # Production scores the artist conflict on normalize_dedup_key,
            # so 'Matue' against 'Matuê' must not read as a mismatch.
            _decision(more_by_artist="Matue"),
            _expect("more_by_artist", {"contains": "matuê"}),
            True,
        ),
    ],
    ids=["contains_hit", "contains_miss", "contains_diacritic_fold"],
)
def test_matcher_scores_the_expected_verdict(decision, expect, ok):
    assert (mismatches(decision, expect) == []) is ok


def test_any_of_passes_when_either_alternative_does():
    """The contradictory prompts have two correct endpoints: ask_followup, or
    conflicting flags left for the constraint builder."""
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

    # Missing one conflicting flag would slip a broken turn through, so every
    # alternative's failure is reported and labeled.
    problems = mismatches(_decision(more_by_artist="The Beatles"), expect)
    assert problems
    assert any(problem.startswith("alternative 1:") for problem in problems)
    assert any(problem.startswith("alternative 2:") for problem in problems)


# --- a malformed data file is loud --------------------------------------------


@pytest.mark.parametrize(
    "expect, message",
    [
        (_expect("similar_to_artists", {"contain": "radiohead"}), "unknown matcher"),
        (_expect("similar_to_artist", {"contains": "radiohead"}), "unknown flag path"),
    ],
    ids=["unknown_matcher", "unknown_flag_path"],
)
def test_a_typo_in_the_data_file_raises_instead_of_scoring(expect, message):
    with pytest.raises(GridError, match=message):
        mismatches(_decision(), expect)


# --- the shipped grid ----------------------------------------------------------


def test_the_shipped_grid_loads_and_every_expect_block_is_sound():
    """prompts.json is the source of truth for every consumer, so its flag
    paths have to keep matching PlanFlags."""
    cases = load_cases()
    groups = Counter(case.group for case in cases)
    assert groups == {"grid": 16, "contradictory": 4, "taste_statement": 3}
    assert len({case.tag for case in cases}) == len(cases)
    validate(cases)


