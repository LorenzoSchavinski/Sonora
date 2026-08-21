"""§15 campaign harness plumbing: the composite (arm, cohort, prompt) resume
key over the runner core, the unconditional NO_PERSIST record, and the §6.1
conflict path the contradictory prompt set exists to prove. The pipeline's LLM
and lookup stages are never run — no network.
"""
import pytest

from app.services.constraints import ConflictOverride, build_constraints
from app.services.constraints import hints, seed_resolution
from app.services.memory_service import MemoryService
from app.services.planner import PlanDecision, PlanFlags, ScopedValues
from app.services.request_telemetry import (
    HINTS_OFF,
    NO_PERSIST,
    PROPOSER_NAIVE_WORDING,
    persisting,
)
from scripts.measurement.campaign.run import ARMS, build_units, campaign_record
from scripts.measurement.cohorts import load_cohorts
from scripts.measurement.grid import load_cases
from scripts.measurement.runner import run


# --- NO_PERSIST is structural, not a flag ---------------------------------------


def test_every_campaign_record_refuses_to_persist():
    for arm in ARMS:
        record = campaign_record(arm)
        assert NO_PERSIST in record.arms
        assert persisting(record) is False


def test_each_arm_requests_exactly_its_switches():
    assert set(campaign_record("full").arms) == {NO_PERSIST}
    assert set(campaign_record(PROPOSER_NAIVE_WORDING).arms) == {
        NO_PERSIST,
        PROPOSER_NAIVE_WORDING,
    }
    assert set(campaign_record(HINTS_OFF).arms) == {NO_PERSIST, HINTS_OFF}


# --- arm x cohort x prompt over the runner core ----------------------------------


def test_units_pair_each_cohort_with_its_prompt_set():
    cases = load_cases()
    cohorts = load_cohorts()
    runner_cases, units = build_units(list(ARMS), cohorts, cases)

    grid = sum(1 for case in cases if case.group == "grid")
    contradictory = sum(1 for case in cases if case.group == "contradictory")
    assert len(runner_cases) == len(ARMS) * (3 * grid + contradictory)
    assert len({case.tag for case in runner_cases}) == len(runner_cases)
    for tag, unit in units.items():
        assert tag == f"{unit.arm}|{unit.cohort.name}|{unit.case.tag}"
        assert unit.case.group == unit.cohort.prompt_set


async def test_resume_skips_completed_arm_cohort_prompt_rep(tmp_path):
    cohorts = [c for c in load_cohorts() if c.name in ("cold", "contradictory")]
    runner_cases, units = build_units(["full", HINTS_OFF], cohorts, load_cases())
    produced: list[tuple[str, int]] = []

    async def produce(case, rep):
        produced.append((case.tag, rep))
        return {"arm": units[case.tag].arm}

    path = tmp_path / "campaign.jsonl"
    await run(runner_cases, 1, produce, path, pause=0)
    rep1 = list(produced)

    # The interrupted-campaign case: rerunning with more reps redoes nothing
    # already recorded and produces only the missing rep.
    await run(runner_cases, 2, produce, path, pause=0)
    assert produced[: len(rep1)] == rep1
    assert all(rep == 2 for _, rep in produced[len(rep1):])
    assert len(produced) == 2 * len(runner_cases)


# --- the contradictory prompts reach §6.1 ----------------------------------------

# The PlanDecision each contradictory prompt implies when the planner extracts
# faithfully instead of answering ask_followup itself (the expect blocks'
# second alternative), and the §6.1 reason that extraction must trigger.
_CONFLICT_DECISIONS: dict[str, tuple[PlanDecision, str]] = {
    "conflict_artist_en": (
        PlanDecision(
            flags=PlanFlags(more_by_artist="The Beatles", exclude_artists=["the beatles"])
        ),
        "artist_conflict",
    ),
    "conflict_artist_pt": (
        PlanDecision(flags=PlanFlags(more_by_artist="Matuê", exclude_artists=["Matuê"])),
        "artist_conflict",
    ),
    "conflict_genre_en": (
        PlanDecision(
            flags=PlanFlags(
                genres_wanted=ScopedValues(values=["metalcore"]), exclude_genres=["metal"]
            )
        ),
        "genre_conflict",
    ),
    "conflict_genre_pt": (
        PlanDecision(
            flags=PlanFlags(
                genres_wanted=ScopedValues(values=["funk carioca"]), exclude_genres=["funk"]
            )
        ),
        "genre_conflict",
    ),
}


def test_every_shipped_contradictory_case_is_proven_here():
    """A contradictory prompt added to the grid without a conflict proof below
    would join the cohort untested."""
    shipped = {case.tag for case in load_cases() if case.group == "contradictory"}
    assert shipped == set(_CONFLICT_DECISIONS)


@pytest.fixture
def offline_resolution(monkeypatch):
    """MB, Last.fm and Discogs lookups stubbed to misses: the conflicts below
    must fire on normalized keys and fuzzy genre overlap alone, and the test
    must not touch the network either way."""

    async def none(*args, **kwargs):
        return None

    async def empty(*args, **kwargs):
        return []

    for name in ("resolve_artist", "resolve_recording", "artist_bio", "artist_info"):
        monkeypatch.setattr(seed_resolution, name, none)
    for name in ("artist_top_tags", "track_top_tags"):
        monkeypatch.setattr(seed_resolution, name, empty)
    monkeypatch.setattr(seed_resolution, "lastfm_enabled", lambda: False)
    for name in ("artist_tag_neighbors", "artist_relationships", "similar_artists", "related_artists"):
        monkeypatch.setattr(hints, name, empty)


@pytest.mark.parametrize("tag", sorted(_CONFLICT_DECISIONS))
async def test_contradictory_flags_hit_the_conflict_validator(db, offline_resolution, tag):
    decision, reason = _CONFLICT_DECISIONS[tag]
    out = await build_constraints(decision, "campaign-conflict-test", MemoryService(db))
    assert isinstance(out, ConflictOverride)
    assert out.reason == reason
