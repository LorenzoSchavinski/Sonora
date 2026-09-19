"""Campaign harness plumbing: the composite (arm, cohort, prompt) resume key
over the runner core, the unconditional NO_PERSIST record, and the conflict
path the contradictory prompt set exists to prove. No LLM or lookup runs.
"""
from collections import Counter

import pytest

from app.services.constraints import ConflictOverride, build_constraints
from app.services.constraints import hints, seed_resolution
from app.services.memory_service import MemoryService
from app.services.planner import PlanDecision, PlanFlags, ScopedValues
from app.services.request_telemetry import (
    HINTS_OFF,
    NO_PERSIST,
    PROPOSER_NAIVE_WORDING,
    RequestRecord,
    persisting,
)
from scripts.measurement.campaign.run import (
    ARMS,
    _focus_branch,
    Unit,
    build_units,
    campaign_record,
    run_turn,
    summarize,
)
from scripts.measurement.cohorts import load_cohorts
from scripts.measurement.grid import load_cases
from scripts.measurement.runner import Row


# --- NO_PERSIST is structural, not a flag ---------------------------------------


def test_every_campaign_record_refuses_to_persist():
    for arm in ARMS:
        record = campaign_record(arm)
        assert NO_PERSIST in record.arms
        assert persisting(record) is False

    # Each arm requests exactly its own switches, nothing more.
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
    excluded = sum(
        1
        for cohort in cohorts
        for case in cases
        if case.group == cohort.prompt_set and _focus_branch(case)
    )
    assert len(runner_cases) == len(ARMS) * (3 * grid + contradictory) - excluded
    assert len({case.tag for case in runner_cases}) == len(runner_cases)
    for tag, unit in units.items():
        assert tag == f"{unit.arm}|{unit.cohort.name}|{unit.case.tag}"
        assert unit.case.group == unit.cohort.prompt_set


def test_the_wording_arm_drops_the_focus_branch_cells():
    """A more_by turn skips the proposer, so the naive-wording arm has nothing
    to measure and the cells leave its plan instead of becoming false rows."""
    cases = load_cases()
    cohorts = load_cohorts()
    runner_cases, units = build_units(list(ARMS), cohorts, cases)

    dropped = {
        f"{PROPOSER_NAIVE_WORDING}|{cohort.name}|{case.tag}"
        for cohort in cohorts
        for case in cases
        if case.group == cohort.prompt_set and _focus_branch(case)
    }
    assert dropped and dropped.isdisjoint(units)

    per_arm = Counter(case.tag.split("|", 1)[0] for case in runner_cases)
    assert per_arm["full"] - per_arm[PROPOSER_NAIVE_WORDING] == len(dropped)


async def test_wrong_planner_action_fails_grid_gate(monkeypatch):
    cohort = load_cohorts()[0]
    case = next(case for case in load_cases() if case.group == "grid")
    case = type(case)("grid-gate", case.prompt, {"action": "recommend"}, case.group)
    unit = Unit("full", cohort, case)

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    class _FakeRow:
        id = 1

    async def fake_profile(*args, **kwargs):
        return _FakeRow()

    async def fake_draft(*args, **kwargs):
        return _FakeRow()

    async def fake_plan(*args, **kwargs):
        return PlanDecision(action="ask_followup")

    async def unexpected_recommendation(*args, **kwargs):
        raise AssertionError("a mismatched planner decision must stop the turn")

    from scripts.measurement.campaign import run as campaign_run

    monkeypatch.setattr(campaign_run, "SessionLocal", lambda: FakeSession())
    monkeypatch.setattr(campaign_run.profile_service, "get_profile", fake_profile)
    monkeypatch.setattr(
        campaign_run.conversation_service, "create_or_reuse_draft", fake_draft
    )
    monkeypatch.setattr(campaign_run.planner, "plan", fake_plan)
    monkeypatch.setattr(
        campaign_run.recommendation_service,
        "generate_recommendations",
        unexpected_recommendation,
    )

    record = RequestRecord(arms={NO_PERSIST: False})
    mismatches = await run_turn(unit, record, "on")
    payload = {
        "arm": "full",
        "cohort": cohort.name,
        "prompt": case.tag,
        "record": record.payload(),
        "grid_mismatches": mismatches,
    }
    row = Row(
        case=f"full|{cohort.name}|{case.tag}",
        rep=1,
        at="2026-08-24T00:00:00+00:00",
        elapsed=0.0,
        ok=True,
        error=None,
        data=payload,
    )

    assert mismatches
    assert summarize([row]).exit_code(1) == 1


def _row(tag: str, *, ok: bool = True, outcome: str = "ok", degraded: bool = False) -> Row:
    return Row(
        case=tag,
        rep=1,
        at="2026-08-21T00:00:00+00:00",
        elapsed=0.0,
        ok=ok,
        error=None if ok else "RuntimeError: planner outage",
        data={} if not ok else {"record": {"outcome": outcome, "degraded": degraded}},
    )


def test_the_summary_reports_the_four_endings_separately():
    """A degraded turn and a skipped turn are both runner-ok rows; counting
    `row.ok` alone read a campaign of outage apologies as N/N ok."""
    rows = [
        _row("full|cold|base_recommend"),
        _row("full|cold|wants_novelty", degraded=True),
        _row("full|cold|more_by_artist", outcome="skipped"),
        _row("full|cold|exclude_artists", ok=False),
    ]

    summary = summarize(rows)

    assert (summary.ok, summary.degraded, summary.skipped, summary.error) == (1, 1, 1, 1)



# --- the contradictory prompts reach the conflict validator ----------------------

# One conflict decision per conflict kind (artist, genre); the grid also ships
# a pt-BR variant of each, but the validator scores on normalized keys and
# fuzzy genre overlap, not language, so the second language is not a second
# code path.
_CONFLICT_DECISIONS: dict[str, tuple[PlanDecision, str]] = {
    "conflict_artist_en": (
        PlanDecision(
            flags=PlanFlags(more_by_artist="The Beatles", exclude_artists=["the beatles"])
        ),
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
}


@pytest.fixture
def offline_resolution(monkeypatch):
    """Every lookup stubbed to a miss, so the conflicts must fire on normalized
    keys and fuzzy genre overlap alone."""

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
    out = await build_constraints(
        decision, "campaign-conflict-test", MemoryService(db), conversation_id=1
    )
    assert isinstance(out, ConflictOverride)
    assert out.reason == reason
