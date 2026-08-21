"""§15 request record: the record itself (timings, sub-timings, LLM retry
accounting, model attribution, JSON payload, emission) and its wiring —
per-stage and per-provider timings, the per-track rows that only exist at
`_finish_v2`, the funnel's new home, and one-row-per-request emission across
every planner action and every way a turn can end, from the route and from the
measurement harness that collects the campaign data.
"""
import asyncio
import importlib
import io
import json
import logging
from dataclasses import replace
from time import sleep

import pytest
from fastapi import HTTPException

from app.api import recommendations
from app.catalog import enrichment_v2
from app.catalog.search.candidate import CandidateTrack
from app.config import Settings
from app.llm import roles
from app.llm.base import LLMResponse
from app.logging_config import TELEMETRY_LOGGER
from app.models.profile import UserProfile
from app.services import (
    catalog_verifier,
    planner,
    recommendation_service,
    request_telemetry,
    responder,
)
from app.services.candidate_roles import VALIDATION_BACKFILL
from app.services.catalog_verifier import VerificationBatch, VerificationCounts
from app.services.constraints.model import (
    ConflictOverride,
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
)
from app.services.planner import PlanDecision, PlanFlags
from app.services.proposer import ProposalBatch, ProposedTrack
from app.services.request_telemetry import (
    DeliveredTrack,
    NoveltyOverlap,
    RequestRecord,
    RoleModel,
    substage,
)

# Everything `generate_recommendations` times itself; the planner and
# constraint-builder stages belong to whoever called it.
_V2_STAGES = {
    "proposer", "verification", "seen_filter", "enrichment", "gates", "ranker",
    "responder", "output_validation", "persist",
}


def _delivered(source: str = "deezer") -> DeliveredTrack:
    return DeliveredTrack(
        artist="Björk", title="Jóga", artist_key="bjork", source=source,
        alt_sources=["itunes"], provenance={"genres": "musicbrainz"},
        roles=[VALIDATION_BACKFILL], score_band="strong", rank_score=1.5,
        genres=["art pop"], country="IS", release_year=1997,
        has_preview=True, validation_backfill=True, justification="glacial and warm",
    )


@pytest.fixture
def telemetry_stream():
    """The dedicated telemetry logger's raw output. caplog cannot serve here:
    configure_logging() takes that logger off propagation, since its lines are
    parsed as data rather than read as logs."""
    logger = logging.getLogger(TELEMETRY_LOGGER)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    yield stream
    logger.removeHandler(handler)
    logger.setLevel(previous)


# --- the record ---------------------------------------------------------------


def test_stage_records_elapsed_seconds():
    record = RequestRecord()
    with record.stage("proposer"):
        sleep(0.01)
    assert record.timings["proposer"] >= 0.01
    assert record.total >= record.timings["proposer"]


def test_stage_accumulates_a_stage_that_runs_twice():
    """The responder answers a second time when §13 repair drops every pick —
    the request paid for both calls."""
    record = RequestRecord()
    for _ in range(2):
        with record.stage("responder"):
            sleep(0.01)
    assert record.timings["responder"] >= 0.02


def test_stage_times_a_failing_body_without_swallowing_it():
    record = RequestRecord()
    with pytest.raises(RuntimeError):
        with record.stage("proposer"):
            raise RuntimeError("provider down")
    assert "proposer" in record.timings


def test_substage_aggregates_total_max_and_call_count():
    record = RequestRecord()
    for seconds in (0.01, 0.03):
        with record.substage("verification", "spotify"):
            sleep(seconds)

    timing = record.substages["verification"]["spotify"]
    assert timing.calls == 2
    assert timing.total >= 0.04
    assert 0.03 <= timing.max < timing.total


def test_substages_stay_out_of_the_top_level_stage_timings():
    """The whole point of the nesting: an aggregator must be able to tell what
    the verification stage cost from what spotify cost inside it."""
    record = RequestRecord()
    with record.stage("verification"):
        with record.substage("verification", "deezer"):
            sleep(0.01)

    assert set(record.timings) == {"verification"}
    assert set(record.substages["verification"]) == {"deezer"}


def test_substage_helper_is_a_no_op_without_a_record():
    """Every stage that owns sub-timings is reachable without a record."""
    with substage(None, "verification", "deezer"):
        pass


def test_payload_carries_the_delivered_provider_distribution():
    record = RequestRecord()
    record.funnel.update({"proposed": 10, "delivered": 2})
    record.planner_action = "recommend"
    record.planner_flags = ["similar_to_artists"]
    record.tracks = [_delivered(), _delivered("itunes")]

    payload = json.loads(json.dumps(record.payload()))

    assert payload["request_id"] == record.request_id
    assert payload["funnel"] == {"proposed": 10, "delivered": 2}
    assert payload["planner_action"] == "recommend"
    assert payload["planner_flags"] == ["similar_to_artists"]
    assert payload["arms"] == {}  # §15d default: no arm requested, no arm applied
    assert payload["novelty_overlap"] is None
    assert payload["delivered_sources"] == {"deezer": 1, "itunes": 1}
    assert payload["tracks"][0]["artist_key"] == "bjork"
    assert payload["tracks"][0]["validation_backfill"] is True
    assert payload["tracks"][0]["justification"] == "glacial and warm"


def test_payload_carries_the_substage_llm_and_model_sections():
    record = RequestRecord()
    with record.substage("constraint_builder", "bio"):
        sleep(0.01)
    stage = record.llm_stage("responder")
    stage.attempts = 2
    stage.backoff_seconds = 2.5
    stage.fallback = True

    payload = json.loads(json.dumps(record.payload()))

    bio = payload["substages"]["constraint_builder"]["bio"]
    assert bio["calls"] == 1 and bio["total"] >= 0.01 and bio["max"] == bio["total"]
    assert payload["llm"] == {
        "responder": {
            "attempts": 2, "backoff_seconds": 2.5, "fallback": True,
            "served_provider": None, "served_model": None,
        }
    }
    # Resolved from llm/roles.py, the same path /health reports: `models` names
    # the CONFIGURED assignment for every role, on every row. Who actually
    # answered is llm[role].served_*, stamped only for roles that ran.
    assert set(payload["models"]) == {"planner", "proposer", "profile", "responder"}
    assert set(payload["models"]["planner"]) == {"provider", "model"}


def test_degraded_is_orthogonal_to_the_outcome():
    """A turn can end fine for the request and still have run through a failure
    path — the two axes answer different questions and neither implies the
    other."""
    record = RequestRecord()
    assert record.payload()["degraded"] is False

    record.degraded = True
    payload = record.payload()

    assert (payload["outcome"], payload["degraded"]) == ("ok", True)


def test_payload_keeps_both_novelty_numbers():
    record = RequestRecord(novelty_overlap=NoveltyOverlap(overlapping=2, delivered=5))
    assert record.payload()["novelty_overlap"] == {"overlapping": 2, "delivered": 5}


def test_emit_writes_exactly_one_json_line(telemetry_stream):
    record = RequestRecord()
    record.tracks = [_delivered()]

    record.emit()

    lines = telemetry_stream.getvalue().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["tracks"][0]["title"] == "Jóga"


# --- the wiring ---------------------------------------------------------------


def _candidate(artist: str, title: str, **fields) -> CandidateTrack:
    return CandidateTrack(
        source="deezer", source_id=f"{artist}:{title}", title=title, artist=artist,
        **fields,
    )


def _constraints() -> ConstraintSet:
    return ConstraintSet(
        grounding=GroundingContext(seed_artists=[], seed_songs=[], hints=[]),
        gates=Gates(
            artist_blocks=set(),
            track_blocks=set(),
            focus_artist=None,
            exclude_genres=[],
            genre_gate=None,
            country_gate=None,
        ),
        ranker=RankerDirectives(
            target_genres=[],
            target_countries=[],
            novelty=False,
            fresh=False,
            exclusive_genres=False,
            exclusive_countries=False,
            exclude_genres_active=False,
            profile_neutral=True,
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=set(),
            profile_grounded_only=False,
            novelty_instruction=False,
            fresh_instruction=False,
        ),
    )


async def _run_v2(db, monkeypatch, session_id: str, record: RequestRecord):
    """The real v2 tail — only the two LLM stages and the enrichment fan-out
    are faked, so the timings and the per-track rows come from the real path."""
    verified = [
        _candidate(
            "Björk", "Jóga", genres=["Art Pop"], country="IS", release_year=1997,
            preview_url="https://preview/joga",
        ),
        _candidate("Portishead", "Roads"),
    ]

    async def propose(_plan, _constraints, record=None):
        return ProposalBatch(
            tracks=[ProposedTrack(artist=c.artist, title=c.title) for c in verified],
            raw_count=len(verified),
            blocklisted=0,
            malformed=0,
        )

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        return VerificationBatch(
            candidates=verified,
            counts=VerificationCounts(strict_resolved=len(verified)),
        )

    async def enrich(candidates, _db, _record=None):
        for candidate in candidates:
            candidate.provenance = {"genres": "musicbrainz"}

    async def respond(_message, _flags, _grounding, _pool, _k_deliver, **_kwargs):
        return {"message": "here you go", "picks": [{"id": 1, "justification": "enjoy"}]}

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)
    monkeypatch.setattr(recommendation_service, "enrich_candidates", enrich)
    monkeypatch.setattr(recommendation_service.responder, "respond", respond)

    profile = UserProfile(session_id=session_id, profile_text="likes rock")
    db.add(profile)
    await db.flush()
    return await recommendation_service.generate_recommendations(
        profile, "recommend something", 5, session_id, db,
        plan=PlanDecision(), constraints=_constraints(), record=record,
    )


async def test_every_v2_stage_is_timed_onto_the_callers_record(db, monkeypatch):
    record = RequestRecord()

    result = await _run_v2(db, monkeypatch, "telemetry-stages", record)

    assert set(record.timings) == _V2_STAGES
    # The funnel's home: the response ships the record's own dict.
    assert result["verification_counts"] is record.funnel


async def test_delivered_tracks_keep_the_evidence_the_response_drops(db, monkeypatch):
    record = RequestRecord()

    result = await _run_v2(db, monkeypatch, "telemetry-tracks", record)

    assert sorted(t.title for t in record.tracks) == sorted(
        item["title"] for item in result["items"]
    )
    joga = next(track for track in record.tracks if track.title == "Jóga")
    assert joga.artist_key == "bjork"
    assert joga.genres == ["art pop"]  # the ranker's vector, not the raw field
    assert joga.provenance == {"genres": "musicbrainz"}
    assert joga.country == "IS"
    assert joga.release_year == 1997
    assert joga.has_preview is True
    assert next(t for t in record.tracks if t.title == "Roads").has_preview is False
    # One responder pick, one §13 backfill filling the second slot.
    assert sum(track.validation_backfill for track in record.tracks) == 1
    assert record.delivered_sources == {"deezer": 2}
    # The responder's own text, so an offline justification review is a read
    # over the emitted rows rather than a second collection pass. Matched by
    # role, not by position: which of the two the responder picked is the
    # ranker's business.
    picked = next(track for track in record.tracks if not track.validation_backfill)
    backfilled = next(track for track in record.tracks if track.validation_backfill)
    assert picked.justification == "enjoy"
    assert backfilled.justification  # §13's role template, never blank


async def test_the_pipeline_does_not_emit_on_its_own(db, monkeypatch, telemetry_stream):
    """Emission belongs to whoever created the record: the route emits once for
    every planner action, so a second emit here would double every row."""
    await _run_v2(db, monkeypatch, "telemetry-no-double", RequestRecord())

    assert telemetry_stream.getvalue() == ""


# --- sub-timings on the real stages --------------------------------------------


async def test_verification_bills_each_catalog_provider_separately(monkeypatch):
    """The stage timing alone cannot say which of the four providers the
    fan-out was waiting on, which is what a per-provider budget needs."""
    record = RequestRecord()

    async def slow(_query, _limit):
        await asyncio.sleep(0.02)
        return []

    async def quick(_query, _limit):
        return []

    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "spotify", slow)
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", quick)

    await catalog_verifier.verify_proposals(
        [
            ProposedTrack(artist="Björk", title="Jóga"),
            ProposedTrack(artist="Portishead", title="Roads"),
        ],
        ["deezer", "spotify"],
        record=record,
    )

    section = record.substages["verification"]
    assert set(section) == {"deezer", "spotify"}
    assert section["spotify"].calls == 2  # once per proposal
    assert section["spotify"].total > section["deezer"].total


async def test_enrichment_bills_each_source_separately(db, monkeypatch):
    """The §9 chain is sequential per track, so the stage total says nothing
    about which link a per-source timeout would have to fit."""
    record = RequestRecord()

    def fetcher(name: str):
        async def fetch(_title, _artist):
            if name == "discogs":
                await asyncio.sleep(0.02)
            return None

        return fetch

    monkeypatch.setattr(
        enrichment_v2,
        "_SOURCES",
        tuple(
            replace(source, fetch=fetcher(source.name))
            for source in enrichment_v2._SOURCES
        ),
    )

    await enrichment_v2.enrich_candidates([_candidate("Björk", "Jóga")], db, record)

    section = record.substages["enrichment"]
    assert set(section) == {"musicbrainz", "lastfm", "deezer", "discogs"}
    assert section["discogs"].total > section["musicbrainz"].total


# --- LLM retry attribution -----------------------------------------------------


class _RateLimited(Exception):
    def __init__(self):
        super().__init__("Rate limit reached. Please try again in 2.5s.")
        self.status_code = 429


class _ScriptedLLM:
    """Scripted provider: each outcome is an exception to raise or content."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)

    async def generate(self, _messages, temperature, max_tokens, *, response_format=None):
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResponse(content=outcome)


async def test_planner_attempts_backoff_and_fallback_land_on_the_record(db, monkeypatch):
    """A stage timing that silently contains a 429 sleep and a whole second
    provider attempt produces a p95 that bakes in the retry it should hold."""
    record = RequestRecord()
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(
        planner,
        "get_llm_for_role",
        lambda _role: _ScriptedLLM([_RateLimited(), _RateLimited()]),
    )
    monkeypatch.setattr(
        planner,
        "get_fallback_llm_for_role",
        lambda _role: _ScriptedLLM([json.dumps({"action": "recommend", "flags": {}})]),
    )

    decision = await planner.plan("telemetry-llm", "me recomenda algo", db, record)

    assert decision.action == "recommend"
    stage = record.llm["planner"]
    assert stage.attempts == 3  # two on the primary, one on the fallback provider
    assert stage.backoff_seconds == 2.5
    assert stage.fallback is True
    assert sleeps == [2.5]


async def test_a_primary_served_role_is_stamped_explicitly(db, monkeypatch):
    """served_* null must mean exactly one thing — no accepted answer — so the
    primary is named when it serves rather than implied by the null."""
    monkeypatch.setattr(
        planner,
        "get_llm_for_role",
        lambda _role: _ScriptedLLM([json.dumps({"action": "recommend", "flags": {}})]),
    )
    record = RequestRecord()

    await planner.plan("telemetry-primary-model", "me recomenda algo", db, record)

    stage = record.llm["planner"]
    configured = record.models["planner"]
    assert stage.fallback is False
    assert (stage.served_provider, stage.served_model) == (
        configured.provider, configured.model
    )


async def test_a_fallback_served_role_names_the_model_that_answered(db, monkeypatch):
    """The campaign compares models, so a row that credits the primary for an
    answer the secondary wrote is a silently misattributed sample. `models`
    keeps naming what the request was configured as — the served pair is
    additive, on llm[role]."""
    async def fake_sleep(_seconds):
        pass

    settings = Settings(
        PLANNER_FALLBACK_PROVIDER="groq", PLANNER_FALLBACK_MODEL="secondary-model"
    )
    monkeypatch.setattr(roles, "get_settings", lambda: settings)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(
        planner,
        "get_llm_for_role",
        lambda _role: _ScriptedLLM([_RateLimited(), _RateLimited()]),
    )
    monkeypatch.setattr(
        planner,
        "get_fallback_llm_for_role",
        lambda _role: _ScriptedLLM([json.dumps({"action": "recommend", "flags": {}})]),
    )
    record = RequestRecord()

    await planner.plan("telemetry-fallback-model", "me recomenda algo", db, record)

    stage = record.llm["planner"]
    assert stage.fallback is True
    assert (stage.served_provider, stage.served_model) == ("groq", "secondary-model")
    assert record.models["planner"] == RoleModel(*roles.role_assignment()["planner"])


def _responder_fallback(monkeypatch, primary: list, fallback: list | None) -> None:
    """Script the responder's two providers and configure a resolvable fallback
    pair, so the served-by stamp has real names to resolve."""
    settings = Settings(
        RESPONDER_FALLBACK_PROVIDER="groq", RESPONDER_FALLBACK_MODEL="secondary-model"
    )
    monkeypatch.setattr(roles, "get_settings", lambda: settings)
    # ONE instance per provider, not one per call: a turn can call the responder
    # twice (§13 repair re-entering the no-candidates mode), and a lambda that
    # rebuilt the script would hand call 2 the same response as call 1 — making
    # every multi-call sequence untestable while looking like it passed.
    primary_llm = _ScriptedLLM(primary)
    fallback_llm = _ScriptedLLM(fallback) if fallback is not None else None
    monkeypatch.setattr(responder, "get_llm_for_role", lambda _role: primary_llm)
    monkeypatch.setattr(
        responder, "get_fallback_llm_for_role", lambda _role: fallback_llm
    )


_RESPONDER_OK = '{"message": "aqui vai", "picks": [{"id": 1, "justification": "ok"}]}'
_NO_CANDIDATES_OK = '{"message": "nada dessa vez", "picks": []}'


async def test_the_twice_running_responder_credits_who_served_last(monkeypatch):
    """The responder can answer twice in one turn (§13 repair re-enters the
    no-candidates mode): the second accepted answer is the one that shipped, so
    it overwrites the first stamp — in either order, with no state to restore."""
    async def fake_sleep(_seconds):
        pass

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    record = RequestRecord()
    configured = record.models["responder"]

    # First call: the primary serves the recommend mode.
    _responder_fallback(monkeypatch, primary=[_RESPONDER_OK], fallback=None)
    await responder.respond(
        "quero rock", PlanFlags(), GroundingContext(seed_artists=[], seed_songs=[], hints=[]),
        [_candidate("Björk", "Jóga")], 5, record=record,
    )
    stage = record.llm["responder"]
    assert (stage.served_provider, stage.served_model) == (
        configured.provider, configured.model
    )

    # Second call: the primary is down, the fallback serves the no-candidates
    # mode — the shipped answer is now the secondary's.
    _responder_fallback(
        monkeypatch, primary=[_RateLimited(), _RateLimited()], fallback=[_NO_CANDIDATES_OK]
    )
    summary = await responder.respond_no_candidates("quero rock", ["fact"], record=record)

    assert summary == "nada dessa vez"
    assert stage.fallback is True
    assert (stage.served_provider, stage.served_model) == ("groq", "secondary-model")


async def test_the_twice_running_responder_restores_primary_attribution(monkeypatch):
    """The reverse order: a fallback-served first call must not stick once the
    primary serves the answer that actually ships."""
    async def fake_sleep(_seconds):
        pass

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    record = RequestRecord()
    configured = record.models["responder"]

    _responder_fallback(
        monkeypatch, primary=[_RateLimited(), _RateLimited()], fallback=[_RESPONDER_OK]
    )
    await responder.respond(
        "quero rock", PlanFlags(), GroundingContext(seed_artists=[], seed_songs=[], hints=[]),
        [_candidate("Björk", "Jóga")], 5, record=record,
    )
    stage = record.llm["responder"]
    assert (stage.served_provider, stage.served_model) == ("groq", "secondary-model")

    _responder_fallback(monkeypatch, primary=[_NO_CANDIDATES_OK], fallback=None)
    await responder.respond_no_candidates("quero rock", ["fact"], record=record)

    assert stage.fallback is True  # the attempt happened; the flag is history
    assert (stage.served_provider, stage.served_model) == (
        configured.provider, configured.model
    )


async def test_a_fallback_that_produced_nothing_usable_credits_no_one(monkeypatch):
    """A payload that parses but says nothing is rejected downstream of the
    parse — stamping there would credit the fallback for an answer the listener
    never got, exactly the poisoned row the campaign cannot detect."""
    async def fake_sleep(_seconds):
        pass

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    record = RequestRecord()
    _responder_fallback(
        monkeypatch,
        primary=[_RateLimited(), _RateLimited()],
        fallback=['{"message": "   ", "picks": []}'],
    )

    with pytest.raises(responder.ResponderFailure):
        await responder.respond_no_candidates("quero rock", ["fact"], record=record)

    stage = record.llm["responder"]
    assert stage.fallback is True
    assert stage.served_provider is None and stage.served_model is None


async def test_a_blank_recommend_message_ships_a_template_and_credits_no_one(
    monkeypatch,
):
    """The payload parsed and its picks looked usable, but the message half was
    blank: the summary the listener reads is the backend's template and every
    justification is a §13 backfill. The row owes both facts — degraded, and
    nobody credited for prose that was never written."""
    _responder_fallback(
        monkeypatch,
        primary=['{"message": "   ", "picks": [{"id": 1, "justification": "ok"}]}'],
        fallback=None,
    )
    pool = [_candidate("Björk", "Jóga"), _candidate("Portishead", "Roads")]
    record = RequestRecord(funnel={"ranked": len(pool)})

    result = await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), _constraints(), pool, 5,
        gate_batch=pool, record=record,
    )

    assert result.summary.startswith("We found 2 verified track(s)")
    assert result.counts["responder_fallback"] == 1
    assert record.degraded is True
    stage = record.llm["responder"]
    assert (stage.served_provider, stage.served_model) == (None, None)


async def test_an_answer_discarded_by_repair_withdraws_its_credit(monkeypatch):
    """§13 repair can drop every pick of an ACCEPTED payload, and the turn then
    re-enters the no-candidates mode. When that second call fails too, nothing
    the first answer produced reached the listener — a row still crediting it
    would count a template-only turn as a sample of that model's prose."""
    _responder_fallback(
        monkeypatch, primary=[_RESPONDER_OK, "not json", "not json"], fallback=None
    )
    constraints = _constraints()
    constraints.gates.genre_gate = ["metal"]
    pool = [
        _candidate("Björk", "Jóga", genres=["art pop"]),
        _candidate("Portishead", "Roads", genres=["trip hop"]),
    ]
    record = RequestRecord(funnel={"ranked": len(pool)})

    result = await recommendation_service._respond_v2(
        "só metal", PlanDecision(), constraints, pool, 5,
        gate_batch=pool, record=record,
    )

    assert result.picks == []
    assert record.funnel["validation_dropped_all"] == 1
    assert record.degraded is True
    stage = record.llm["responder"]
    assert (stage.served_provider, stage.served_model) == (None, None)


async def test_a_degraded_planner_turn_still_reports_its_action(db, monkeypatch):
    """§15 slices its rows by action, so the deterministic §3.1 degradations
    have to report one too."""
    record = RequestRecord()

    def unavailable(role):
        raise ValueError(f"Unknown LLM provider '' for role {role!r}")

    monkeypatch.setattr(planner, "get_llm_for_role", unavailable)

    decision = await planner.plan("telemetry-degraded", "oi", db, record)

    assert decision.fallback_reason == "provider_error"
    assert record.planner_action == "chitchat"


# --- one row per request, whatever the planner decided -------------------------


def _pipeline(monkeypatch) -> None:
    async def generate(_profile, _message, _limit, _session_id, _db, **_kwargs):
        return {"items": [], "summary": "ok", "source_counts": {}}

    monkeypatch.setattr(
        recommendations.recommendation_service, "generate_recommendations", generate
    )


def _conflict(monkeypatch) -> None:
    async def build(_decision, _session_id, _memory, _record=None):
        return ConflictOverride(
            followup_question="mais ou menos Beatles?", reason="artist_conflict"
        )

    monkeypatch.setattr(recommendations, "build_constraints", build)


def _profile_update(monkeypatch) -> None:
    async def update(_db, _session_id, _summary, _message, _record=None):
        return True

    monkeypatch.setattr(recommendations.profile_service, "update_from_feedback", update)


def _chitchat(monkeypatch) -> None:
    async def reply(_message, _recent, _record=None):
        return "oi!"

    monkeypatch.setattr(recommendations.responder, "respond_chitchat", reply)


def _rows(telemetry_stream) -> list[dict]:
    return [json.loads(line) for line in telemetry_stream.getvalue().splitlines()]


async def _route(db, monkeypatch, decision: PlanDecision, patch) -> dict:
    """The real route, with the planner scripted to `decision`."""
    async def plan(_session_id, _message, _db, record=None):
        record.planner_action = decision.action
        return decision

    monkeypatch.setattr(recommendations.planner, "plan", plan)
    if patch is not None:
        patch(monkeypatch)
    db.add(UserProfile(session_id="telemetry-route", profile_text="likes rock"))
    await db.flush()
    return await recommendations.recommend(
        recommendations.RecommendationsRequest(message="mais Beatles, sem Beatles"),
        session_id="telemetry-route",
        db=db,
    )


@pytest.mark.parametrize(
    "decision, patch, action, override",
    [
        (PlanDecision(action="recommend"), _pipeline, "recommend", None),
        (PlanDecision(action="recommend"), _conflict, "ask_followup", "artist_conflict"),
        (PlanDecision(action="ask_followup", followup_question="qual estilo?"), None,
         "ask_followup", None),
        (PlanDecision(action="update_profile", feedback_summary="curto jazz"),
         _profile_update, "update_profile", None),
        (PlanDecision(action="chitchat"), _chitchat, "chitchat", None),
        (PlanDecision(action="chitchat", fallback_reason="provider_error"), None,
         "chitchat", None),
    ],
    ids=["recommend", "conflict_override", "ask_followup", "update_profile",
         "chitchat", "planner_outage"],
)
async def test_every_planner_action_emits_exactly_one_row(
    db, monkeypatch, telemetry_stream, decision, patch, action, override
):
    """The contradictory-intent cohort exits through the conflict override and
    used to produce no telemetry at all — that whole cohort was unmeasurable.

    §6.1's override is authoritative, so its row reports the action that
    actually answered the turn, not the planner's `recommend`; `conflict_override`
    is what separates it from an ask_followup the planner emitted itself.
    """
    await _route(db, monkeypatch, decision, patch)

    rows = _rows(telemetry_stream)
    assert len(rows) == 1
    assert rows[0]["planner_action"] == action
    assert rows[0]["conflict_override"] == override
    assert rows[0]["outcome"] == "ok"


@pytest.mark.parametrize(
    "decision, patch, stage",
    [
        (PlanDecision(action="update_profile", feedback_summary="curto jazz"),
         _profile_update, "profile_update"),
        (PlanDecision(action="chitchat"), _chitchat, "responder"),
    ],
    ids=["update_profile", "chitchat"],
)
async def test_the_non_recommend_actions_time_their_llm_call(
    db, monkeypatch, telemetry_stream, decision, patch, stage
):
    """Both answer with a real LLM call of their own, and §14 sets its budgets
    from these timings — an untimed stage is a hole in exactly that data."""
    await _route(db, monkeypatch, decision, patch)

    assert stage in _rows(telemetry_stream)[0]["timings"]


async def test_a_crashed_turn_is_emitted_as_a_failed_row(
    db, monkeypatch, telemetry_stream
):
    """Without an outcome an aggregator counts a request that died mid-pipeline
    as a served one, averaging in its partial timings and truncated funnel."""
    def explode(monkeypatch):
        async def generate(*_args, **_kwargs):
            raise RuntimeError("verification exploded")

        monkeypatch.setattr(
            recommendations.recommendation_service, "generate_recommendations", generate
        )

    with pytest.raises(HTTPException) as raised:
        await _route(db, monkeypatch, PlanDecision(action="recommend"), explode)

    assert raised.value.status_code == 400
    rows = _rows(telemetry_stream)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "error"
    assert rows[0]["error"] == "RuntimeError: verification exploded"


async def test_a_cancelled_turn_is_not_recorded_as_a_served_one(
    db, monkeypatch, telemetry_stream
):
    """CancelledError is a BaseException, so an `except Exception` handler misses
    it and the row would claim a turn nobody was served. It is not an error
    either — the request went away, which an aggregator counts separately."""
    def cancel(monkeypatch):
        async def generate(*_args, **_kwargs):
            raise asyncio.CancelledError()

        monkeypatch.setattr(
            recommendations.recommendation_service, "generate_recommendations", generate
        )

    with pytest.raises(asyncio.CancelledError):
        await _route(db, monkeypatch, PlanDecision(action="recommend"), cancel)

    rows = _rows(telemetry_stream)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "cancelled"
    assert rows[0]["error"] is None


async def test_a_failed_profile_lookup_emits_a_row(db, monkeypatch, telemetry_stream):
    """The lookup runs before anything else, so a failure there used to be a
    request the campaign never saw at all."""
    async def explode(_db, _session_id):
        raise RuntimeError("db gone")

    monkeypatch.setattr(recommendations.profile_service, "get_profile", explode)

    with pytest.raises(RuntimeError):
        await recommendations.recommend(
            recommendations.RecommendationsRequest(message="oi"),
            session_id="telemetry-lookup",
            db=db,
        )

    rows = _rows(telemetry_stream)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "error"
    assert rows[0]["error"] == "RuntimeError: db gone"


async def test_a_telemetry_failure_never_changes_the_response(
    db, monkeypatch, telemetry_stream
):
    """Emission runs in a `finally`: measurement that can raise there replaces
    the reply the user was about to get, which is measurement changing what it
    measures."""
    def broken(*_args, **_kwargs):
        raise RuntimeError("handler down")

    monkeypatch.setattr(request_telemetry._telemetry, "info", broken)

    result = await _route(db, monkeypatch, PlanDecision(action="recommend"), _pipeline)

    assert result["summary"] == "ok"
    assert telemetry_stream.getvalue() == ""


async def test_a_session_with_no_profile_still_emits_a_row(db, telemetry_stream):
    """The 404 runs nothing, but a measurement cohort pointed at the wrong
    session would otherwise produce no rows at all — silent, and overnight."""
    with pytest.raises(HTTPException) as raised:
        await recommendations.recommend(
            recommendations.RecommendationsRequest(message="oi"),
            session_id="telemetry-no-profile",
            db=db,
        )

    assert raised.value.status_code == 404
    rows = _rows(telemetry_stream)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "no_profile"
    assert rows[0]["planner_action"] is None


# --- degraded: the turn that neither succeeded cleanly nor failed ---------------
#
# The third mode every fake above misses. A stage that degrades gracefully still
# answers the listener, so the request ends "ok" — and an aggregator counting
# served turns was counting these, averaging their near-zero timings into the
# p95 and their empty deliveries into the funnel.


async def test_the_planner_outage_apology_is_an_ok_but_degraded_row(
    db, monkeypatch, telemetry_stream
):
    """The live case: the planner's provider is gone, §3.1 answers with the
    honest apology, nothing else in the pipeline ever runs."""
    def unavailable(role):
        raise ValueError(f"Unknown LLM provider '' for role {role!r}")

    monkeypatch.setattr(planner, "get_llm_for_role", unavailable)
    db.add(UserProfile(session_id="telemetry-outage", profile_text="likes rock"))
    await db.flush()

    result = await recommendations.recommend(
        recommendations.RecommendationsRequest(message="me recomenda algo"),
        session_id="telemetry-outage",
        db=db,
    )

    assert result["summary"] == planner.OUTAGE_APOLOGY_EN
    row = _rows(telemetry_stream)[0]
    assert (row["outcome"], row["degraded"]) == ("ok", True)
    assert row["planner_action"] == "chitchat"


async def test_a_clean_turn_is_never_marked_degraded(db, monkeypatch, telemetry_stream):
    await _route(db, monkeypatch, PlanDecision(action="recommend"), _pipeline)

    assert _rows(telemetry_stream)[0]["degraded"] is False


async def test_a_failed_profile_rewrite_is_a_degraded_turn(
    db, monkeypatch, telemetry_stream
):
    """§3.2: the rewrite failed, the profile is untouched and the listener gets
    an apology — the fake returns False rather than raising, which is exactly
    how this path behaves in production."""
    def failing_update(monkeypatch):
        async def update(_db, _session_id, _summary, _message, _record=None):
            return False

        monkeypatch.setattr(
            recommendations.profile_service, "update_from_feedback", update
        )

    await _route(
        db,
        monkeypatch,
        PlanDecision(action="update_profile", feedback_summary="curto jazz"),
        failing_update,
    )

    row = _rows(telemetry_stream)[0]
    assert (row["outcome"], row["degraded"]) == ("ok", True)
    assert row["planner_action"] == "update_profile"


async def test_the_fixed_chitchat_greeting_is_a_degraded_turn(
    db, monkeypatch, telemetry_stream
):
    """A chitchat row is degraded here and on the planner-outage path above; the
    `responder` timing is what separates them — that turn never called one."""
    def failing_chitchat(monkeypatch):
        async def reply(_message, _recent, _record=None):
            raise responder.ResponderFailure("provider_error")

        monkeypatch.setattr(recommendations.responder, "respond_chitchat", reply)

    result = await _route(
        db, monkeypatch, PlanDecision(action="chitchat"), failing_chitchat
    )

    assert result["summary"] == recommendations.CHITCHAT_FALLBACK_EN
    row = _rows(telemetry_stream)[0]
    assert (row["outcome"], row["degraded"]) == ("ok", True)
    assert "responder" in row["timings"]


async def test_a_responder_failure_that_still_delivers_marks_the_row(monkeypatch):
    """Picks ship, so the funnel looks like a served turn — but the message and
    every justification are backend templates."""
    async def failing(*_args, **_kwargs):
        raise responder.ResponderFailure("provider_error")

    monkeypatch.setattr(recommendation_service.responder, "respond", failing)
    pool = [_candidate("Björk", "Jóga"), _candidate("Portishead", "Roads")]
    record = RequestRecord(funnel={"ranked": len(pool)})

    result = await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), _constraints(), pool, 5,
        gate_batch=pool, record=record,
    )

    assert result.counts["delivered"] == 2
    assert (record.outcome, record.degraded) == ("ok", True)


async def test_the_empty_handed_turn_marks_the_row(monkeypatch):
    """§12's zero paths all answer through one frame, and none of them delivers
    a track."""
    async def no_candidates(_message, _facts, *, technical_failure=False, record=None):
        return "nada dessa vez"

    monkeypatch.setattr(
        recommendation_service.responder, "respond_no_candidates", no_candidates
    )
    record = RequestRecord(funnel={"proposed": 0, "ranked": 0})

    result = await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), _constraints(), [], 5,
        gate_batch=[], record=record,
    )

    assert result.picks == []
    assert (record.outcome, record.degraded) == ("ok", True)


# --- the measurement harness ---------------------------------------------------


@pytest.fixture
def harness(monkeypatch):
    """The e2e harness module. Importing it forces the test-mode LLM roles
    through `os.environ.setdefault`; setting the same values first makes that a
    no-op the fixture undoes, so the rest of the suite never sees them."""
    for role in ("PROPOSER", "RESPONDER", "PROFILE"):
        monkeypatch.setenv(f"{role}_PROVIDER", "groq")
        monkeypatch.setenv(f"{role}_MODEL", "openai/gpt-oss-120b")
    return importlib.import_module("scripts.e2e_recommend_test")


async def test_the_harness_marks_a_crashed_prompt(
    db, monkeypatch, telemetry_stream, harness
):
    """The harness is what collects the campaign data, so it owes the route's
    emission contract: a prompt that died is a failed row, not a clean one with
    a funnel that stops where the pipeline did."""
    async def explode(_session_id, _message, _db, record=None):
        raise RuntimeError("planner exploded")

    monkeypatch.setattr(harness.planner, "plan", explode)

    with pytest.raises(RuntimeError):
        await harness._run_prompt(
            db,
            UserProfile(session_id="harness-crash", profile_text="likes rock"),
            "harness-crash",
            "baseline",
            "recommend me something",
        )

    rows = _rows(telemetry_stream)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "error"
    assert rows[0]["error"] == "RuntimeError: planner exploded"


@pytest.mark.parametrize(
    "action, message",
    [("update_profile", "i hate jazz now"), ("chitchat", "hey there")],
)
async def test_the_harness_marks_an_action_it_did_not_execute(
    db, monkeypatch, telemetry_stream, harness, action, message
):
    """The harness deliberately prints these instead of running them, so the
    profile is never mutated. The row still has to say so: an `ok` row missing
    `profile_update`/`responder` reads to an aggregator as those stages costing
    nothing, which is the plausible-but-wrong row this record exists to avoid."""
    decision = PlanDecision(action=action, flags=PlanFlags(), feedback_summary="hates jazz")

    async def planned(_session_id, _message, _db, record=None):
        if record is not None:
            record.planner_action = decision.action
        return decision

    monkeypatch.setattr(harness.planner, "plan", planned)

    await harness._run_prompt(
        db,
        UserProfile(session_id="harness-skip", profile_text="likes rock"),
        "harness-skip",
        "baseline",
        message,
    )

    rows = _rows(telemetry_stream)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "skipped"
    assert rows[0]["planner_action"] == action
    assert "profile_update" not in rows[0]["timings"]
    assert "responder" not in rows[0]["timings"]
