"""The two comparator arms and the no-persist campaign switch.

An arm must change exactly the one thing it names, `record.arms` must report
what applied rather than what was asked for, and nothing may be on by default.
Every provider seam is stubbed and the frames a delivering pipeline must not
fall into raise instead of faking.
"""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.api import recommendations
from app.catalog import enrichment_v2
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key
from app.llm.base import LLMResponse
from app.llm.prompts.proposer_prompt import build_proposer_prompt
from app.models.conversation import Message
from app.models.enrichment_cache import CACHE_PAYLOAD_VERSION, EnrichmentCache
from app.models.profile import UserProfile
from app.models.recommendation import Recommendation
from app.services import (
    planner,
    profile_service,
    proposer,
    recommendation_service,
)
from app.services.catalog_verifier import VerificationBatch, VerificationCounts
from app.services.constraints import build_constraints, hints, seed_resolution
from app.services.constraints.model import (
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
    ResolvedArtist,
)
from app.services.memory_service import MemoryService
from app.services.planner import PlanDecision, PlanFlags
from app.services.proposer import ProposalBatch, ProposedTrack
from app.services.request_telemetry import (
    HINTS_OFF,
    NO_PERSIST,
    PROPOSER_NAIVE_WORDING,
    RequestRecord,
    apply_arm,
    persisting,
    requested,
)
from tests._profile_helpers import ensure_user

SESSION = "arms"
# Stand-in for builder._HANG_GUARD_S: these tests are not about the guard itself.
_GUARD_S = 5.0
ITEM_RULE = "Every item must be released, canonical, catalog-findable."
NAIVE_ITEM_RULE = "Every item must be recognizable and well-known."


async def _count(db, model) -> int:
    return await db.scalar(select(func.count()).select_from(model))


class _ScriptedLLM:
    """One canned response whatever the call looks like, recording the prompt
    it was given — the arms are prompt-level, so the prompt is the evidence."""

    def __init__(self, content: str, prompts: list[str] | None = None):
        self._content = content
        self._prompts = prompts

    async def generate(self, messages, **_kwargs) -> LLMResponse:
        if self._prompts is not None:
            self._prompts.append(messages[-1].content)
        return LLMResponse(content=self._content)


def _candidate(artist: str, title: str) -> CandidateTrack:
    return CandidateTrack(
        source="deezer", source_id=f"{artist}:{title}", title=title, artist=artist
    )


def _constraints(
    focus: ResolvedArtist | None = None,
    blocklist: set[tuple[str, str]] | None = None,
) -> ConstraintSet:
    return ConstraintSet(
        grounding=GroundingContext(seed_artists=[], seed_songs=[], hints=[]),
        gates=Gates(
            artist_blocks=set(),
            track_blocks=set(),
            focus_artist=focus,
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
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=blocklist or set(),
            profile_grounded_only=False,
            fresh_instruction=False,
        ),
    )


# --- the switch vocabulary -----------------------------------------------------


def test_the_switch_vocabulary_defaults_off_and_stays_false_until_applied():
    """An unrequested arm is absent from the row, not merely off, so every
    caller takes the path it took before the arms existed; a requested one
    reads false until the site that applies it actually runs."""
    default = RequestRecord()

    assert default.arms == {}
    assert persisting(default) is True
    assert apply_arm(default, PROPOSER_NAIVE_WORDING) is False
    assert apply_arm(default, HINTS_OFF) is False
    assert default.arms == {}

    requested_record = RequestRecord(arms=requested(HINTS_OFF, PROPOSER_NAIVE_WORDING))

    assert requested_record.payload()["arms"] == {
        HINTS_OFF: False, PROPOSER_NAIVE_WORDING: False,
    }
    assert apply_arm(requested_record, HINTS_OFF) is True
    assert requested_record.payload()["arms"] == {
        HINTS_OFF: True, PROPOSER_NAIVE_WORDING: False,
    }


# --- arm 2: the ablated proposer prompt ----------------------------------------


def test_the_wording_arm_substitutes_one_line_and_nothing_else():
    """The prompt wording is itself the anti-popularity choice, so a second
    difference would split the measured delta across two changes."""
    plan, constraints = PlanDecision(), _constraints()

    control = build_proposer_prompt(plan, constraints).splitlines()
    ablated = build_proposer_prompt(plan, constraints, naive_wording=True).splitlines()

    differing = [pair for pair in zip(control, ablated, strict=True) if pair[0] != pair[1]]
    assert differing == [(ITEM_RULE, NAIVE_ITEM_RULE)]




# --- arm 3: hints off ----------------------------------------------------------


def _seed() -> ResolvedArtist:
    return ResolvedArtist(
        query="Radiohead", resolved=True, artist_id=1, canonical_name="Radiohead"
    )


def _stub_hint_sources(monkeypatch) -> list[str]:
    """The four hint sources, faked; the returned list records which ones ran."""
    calls: list[str] = []

    def fetcher(name: str, names: list[str]):
        async def fetch(*_args, **_kwargs):
            calls.append(name)
            return names

        return fetch

    monkeypatch.setattr(hints, "artist_tag_neighbors", fetcher("mb_tag_neighbors", []))
    monkeypatch.setattr(hints, "artist_relationships", fetcher("mb_relationships", []))
    monkeypatch.setattr(hints, "similar_artists", fetcher("lastfm_similar", ["Thom Yorke"]))
    monkeypatch.setattr(hints, "related_artists", fetcher("deezer_related", []))
    return calls


@pytest.fixture
def catalog(monkeypatch) -> None:
    """Seed resolution answers for one artist; every other lookup is empty, so
    `build_constraints` runs for real and offline."""
    async def resolve_artist(name):
        if name.lower() != "radiohead":
            return None
        return {
            "artist_id": 1, "mbid": "mb-1", "name": "Radiohead",
            "genres": ["art rock"], "tags": [], "country_code": "GB",
        }

    async def resolve_recording(_title, _artist=None):
        return None

    async def nothing(*_args, **_kwargs):
        return None

    async def empty(*_args, **_kwargs):
        return []

    monkeypatch.setattr(seed_resolution, "resolve_artist", resolve_artist)
    monkeypatch.setattr(seed_resolution, "resolve_recording", resolve_recording)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", empty)
    monkeypatch.setattr(seed_resolution, "track_top_tags", empty)
    monkeypatch.setattr(seed_resolution, "artist_bio", nothing)
    monkeypatch.setattr(seed_resolution, "artist_info", nothing)
    monkeypatch.setattr(seed_resolution, "lastfm_enabled", lambda: True)


async def test_the_hints_arm_reaches_the_fan_out_from_the_builder(db, monkeypatch, catalog):
    """The constraint builder is the only caller, so an arm it forgot to thread
    would be an ablation that never happened."""
    calls = _stub_hint_sources(monkeypatch)
    decision = PlanDecision(flags=PlanFlags(similar_to_artists=["Radiohead"]))
    record = RequestRecord(arms=requested(HINTS_OFF))

    constraints = await build_constraints(decision, SESSION, MemoryService(db), record)

    assert constraints.grounding.seed_artists[0].resolved is True  # grounding intact
    assert constraints.grounding.hints == []
    assert calls == []
    assert record.arms == {HINTS_OFF: True}


# --- the no-persist campaign switch --------------------------------------------
#
# One section per store a request touches. The turn still answers and every read
# still sees real state; only the write is dropped.


_PLAN_JSON = json.dumps(
    {
        "action": "recommend",
        "followup_question": None,
        "feedback_summary": None,
        "flags": {
            "similar_to_artists": [],
            "similar_to_songs": [],
            "more_by_artist": None,
            "exclude_artists": [],
            "exclude_genres": [],
            "genres_wanted": {"values": [], "exclusive": False},
            "countries": {"values": [], "exclusive": False},
            "wants_novelty": False,
            "wants_fresh": False,
        },
    }
)


async def _run_v2(
    db, outbox, monkeypatch, user_id: str, constraints: ConstraintSet, record
):
    """The real v2 tail with the LLM and catalog fan-outs stubbed, so
    persistence, the funnel and the arm sites run for real.

    The pool always delivers, so the unreachable frames raise rather than fake a
    live provider call.
    """
    verified = [_candidate("Tame Impala", "Elephant"), _candidate("Portishead", "Roads")]

    async def propose(_plan, _constraints, _record=None):
        return ProposalBatch(
            tracks=[ProposedTrack(artist=c.artist, title=c.title) for c in verified],
            raw_count=len(verified),
            blocklisted=0,
            malformed=0,
        )

    async def discography(_focus, _profile_id, _desired, *, blocklist, degraded):
        return await propose(None, None)

    async def verify(
        _proposals, _providers, *, per_name_limit, record=None, storefront_country=None,
        preferred=None,
    ):
        return VerificationBatch(
            candidates=verified,
            counts=VerificationCounts(strict_resolved=len(verified)),
        )

    async def enrich(_candidates, _db, _record=None):
        assert _record is record
        assert _record.defer_enrichment_cache is True
        return None

    async def respond(_message, _flags, _grounding, _pool, _k_deliver, **_kwargs):
        return {"message": "here you go", "picks": [{"id": 1, "justification": "enjoy"}]}

    async def unreachable(*_args, **_kwargs):
        raise AssertionError("stubbed pipeline reached a live provider seam")

    focused = constraints.gates.focus_artist is not None
    monkeypatch.setattr(
        recommendation_service, "propose_tracks", unreachable if focused else propose
    )
    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", discography)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)
    monkeypatch.setattr(recommendation_service, "enrich_candidates", enrich)
    monkeypatch.setattr(recommendation_service.responder, "respond", respond)
    monkeypatch.setattr(
        recommendation_service.responder, "respond_no_candidates", unreachable
    )

    await ensure_user(db, user_id)
    profile = UserProfile(user_id=user_id, profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        "recommend something", 5, profile.id, db,
        plan=PlanDecision(), constraints=constraints, record=record,
        outbox=outbox,
    )
    return result




async def test_no_persist_keeps_the_user_message_out_of_the_history(
    db, monkeypatch
):
    """The turn's first write, and the one the next run would read back as
    planner context."""
    monkeypatch.setattr(planner, "get_llm_for_role", lambda _role: _ScriptedLLM(_PLAN_JSON))
    record = RequestRecord(arms=requested(NO_PERSIST))

    decision = await planner.plan(SESSION, "me recomenda algo", db, record)

    assert decision.action == "recommend"
    assert await _count(db, Message) == 0
    assert record.arms == {NO_PERSIST: True}


async def test_no_persist_writes_no_recommendation_rows(db, outbox, monkeypatch):
    """These rows are the active blocklist and the exposure counts, so writing
    them would make a campaign watch its own drift."""
    record = RequestRecord(arms=requested(NO_PERSIST))

    result = await _run_v2(
        db, outbox, monkeypatch, "arms-no-persist", _constraints(), record
    )

    assert result["items"]  # the listener is still answered
    assert await _count(db, Recommendation) == 0
    assert await _count(db, Message) == 0
    # A persist that never ran must not read back as a fast persist.
    assert "persist" not in record.timings
    assert record.arms == {NO_PERSIST: True}


async def test_without_the_switch_the_recommendation_rows_are_written(
    db, session_factory, outbox, monkeypatch
):
    record = RequestRecord()

    result = await _run_v2(
        db, outbox, monkeypatch, "arms-persist", _constraints(), record
    )

    job = await outbox.wait_for_job(record.request_id, timeout=1.0)
    assert job is not None and job.state == "succeeded"
    assert job.payload["user_message"]["content"] == "recommend something"
    assert result["items"]
    async with session_factory() as session:
        assert await _count(session, Recommendation) == len(result["items"])
        assert await _count(session, Message) == 2
    assert "persist" in record.timings




class _JsonLLM:
    def __init__(self, payload: dict):
        self._payload = payload

    async def generate_json(self, _messages, temperature, max_tokens=None) -> dict:
        return self._payload


def _stub_profile_llm(monkeypatch) -> None:
    monkeypatch.setattr(
        profile_service,
        "get_llm_for_role",
        lambda _role: _JsonLLM({"added": ["jazz"], "removed": ["rock"]}),
    )


async def _stored_profile(session_factory) -> UserProfile:
    """Read the committed profile through a separate session."""
    async with session_factory() as session:
        return await profile_service.get_profile(session, SESSION)


async def test_no_persist_prepares_without_mutating_the_profile(
    db, session_factory, monkeypatch
):
    """The proposal is returned, while the loaded object and DB stay unchanged."""
    _stub_profile_llm(monkeypatch)
    await ensure_user(db, SESSION)
    profile = UserProfile(
        user_id=SESSION,
        profile_text="likes rock",
        display_text="rock",
        taste_features='{"genres": ["rock"]}',
        preferred_catalog="spotify",
    )
    db.add(profile)
    await db.commit()
    profile_id = profile.id
    record = RequestRecord(arms=requested(NO_PERSIST))
    loaded = await profile_service.get_profile(db, SESSION)

    updated = await profile_service.update_from_feedback(db, profile_id, "curto jazz", record)

    assert updated is not None
    assert dict(updated.values) == {"display_text": "jazz"}
    assert (updated.diff.added, updated.diff.removed) == (("jazz",), ("rock",))
    assert loaded.profile_text == "likes rock"
    assert loaded.display_text == "rock"
    assert loaded.taste_features == '{"genres": ["rock"]}'
    assert loaded.preferred_catalog == "spotify"
    stored = await _stored_profile(session_factory)
    assert stored.profile_text == "likes rock"
    assert stored.display_text == "rock"
    assert stored.taste_features == '{"genres": ["rock"]}'
    assert stored.preferred_catalog == "spotify"
    assert stored.profile_version == 1
    assert record.arms == {NO_PERSIST: True}


ENRICH_ARTIST, ENRICH_TITLE = "Radiohead", "Idioteque"
ENRICH_KEY = track_key(ENRICH_ARTIST, ENRICH_TITLE)


def _stub_cascade(monkeypatch, payload: dict | None) -> None:
    """The enrichment sources, faked to one payload; the cache read and write
    around them stay real."""
    async def fetch(_title, _artist):
        return payload

    monkeypatch.setattr(
        enrichment_v2,
        "_SOURCES",
        tuple(replace(source, fetch=fetch) for source in enrichment_v2._SOURCES),
    )


def _enrich_candidate() -> CandidateTrack:
    return _candidate(ENRICH_ARTIST, ENRICH_TITLE)


def _stale_row() -> EnrichmentCache:
    return EnrichmentCache(
        artist_key=ENRICH_KEY[0],
        title_key=ENRICH_KEY[1],
        payload={
            "version": CACHE_PAYLOAD_VERSION,
            "record": {**enrichment_v2._empty_record(), "genres": ["Cached"]},
            "provenance": {"genres": "musicbrainz"},
        },
        updated_at=datetime.now(timezone.utc) - timedelta(days=365),
    )


async def test_no_persist_writes_no_enrichment_cache_row(db, monkeypatch):
    """Caching this run's fetch would make the next repetition a cache hit, so
    the enrichment timings would measure the campaign's own warm-up."""
    _stub_cascade(monkeypatch, {"genres": ["Art Rock"]})
    candidate = _enrich_candidate()
    record = RequestRecord(arms=requested(NO_PERSIST))

    await enrichment_v2.enrich_candidates([candidate], db, record)

    assert candidate.genres == ["Art Rock"]  # this run is still enriched
    assert await _count(db, EnrichmentCache) == 0
    assert record.enrichment_cache == []
    assert record.arms == {NO_PERSIST: True}


async def test_explicit_deferral_carries_the_enrichment_cache_row_to_the_job(
    db, outbox, monkeypatch
):
    _stub_cascade(monkeypatch, {"genres": ["Art Rock"]})

    await ensure_user(db, SESSION)
    profile = UserProfile(user_id=SESSION, profile_text="likes rock")
    db.add(profile)
    await db.flush()
    record = RequestRecord(defer_enrichment_cache=True)
    await enrichment_v2.enrich_candidates([_enrich_candidate()], db, record)

    assert await _count(db, EnrichmentCache) == 0
    assert len(record.enrichment_cache) == 1
    await record.finalize(
        profile_id=profile.id,
        db=db,
        persistence_payload={
            "kind": "assistant_response",
            "assistant_message": {"content": "ok"},
            "recommendations": [],
        },
        outbox=outbox,
    )
    await outbox.wait_for_job(record.request_id, timeout=1.0)
    assert await _count(db, EnrichmentCache) == 1


