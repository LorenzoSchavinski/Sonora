"""§15d switches: the two comparator arms and the no-persist campaign switch.

Three properties carry the block, and each has a section below.

An arm changes exactly the one thing it names — a second difference between the
two prompts, or a suppressed write that also suppressed a read, makes the
measured delta unattributable to the design decision under test.

`record.arms` reports what APPLIED, never what was asked for. A turn that never
reached the site an arm switches (the §5.3 focus branch skips the proposer; a
request with no resolved seed gathers no hints either way) leaves the arm False,
so an aggregator does not group a full-pipeline row into the ablated cohort.

And with nothing requested every default path is taken, which is the property
that makes the mechanism safe to ship switched off.

Nothing here reaches a provider: every LLM, catalog and enrichment seam is
stubbed, and the two frames a delivering pipeline must not fall into carry
assertion traps rather than fakes.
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
from app.models.enrichment_cache import EnrichmentCache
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

SESSION = "arms"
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
            profile_neutral=True,
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=blocklist or set(),
            profile_grounded_only=False,
            novelty_instruction=False,
            fresh_instruction=False,
        ),
    )


# --- the switch vocabulary -----------------------------------------------------


def test_nothing_is_switched_on_by_default():
    """The safety property: an unrequested arm is not merely off, it is absent
    from the row — production and every direct caller take the same path they
    took before §15d existed."""
    record = RequestRecord()

    assert record.arms == {}
    assert persisting(record) is True
    assert apply_arm(record, PROPOSER_NAIVE_WORDING) is False
    assert apply_arm(record, HINTS_OFF) is False
    assert record.arms == {}


def test_a_requested_arm_is_false_until_its_site_runs():
    record = RequestRecord(arms=requested(HINTS_OFF, PROPOSER_NAIVE_WORDING))

    assert record.payload()["arms"] == {HINTS_OFF: False, PROPOSER_NAIVE_WORDING: False}
    assert apply_arm(record, HINTS_OFF) is True
    assert record.payload()["arms"] == {HINTS_OFF: True, PROPOSER_NAIVE_WORDING: False}


def test_a_caller_without_a_record_takes_the_default_path():
    """Every arm site is reachable without a record (tests call them directly,
    and so does the legacy branch), and no record means no arm."""
    assert apply_arm(None, HINTS_OFF) is False
    assert persisting(None) is True


# --- arm 2: the ablated proposer prompt ----------------------------------------


def test_the_wording_arm_substitutes_one_line_and_nothing_else():
    """§7 makes the wording itself the anti-popularity choice, so the ablation
    is that substitution. Any second difference would leave the measured
    popularity delta attributable to two changes at once."""
    plan, constraints = PlanDecision(), _constraints()

    control = build_proposer_prompt(plan, constraints).splitlines()
    ablated = build_proposer_prompt(plan, constraints, naive_wording=True).splitlines()

    differing = [pair for pair in zip(control, ablated, strict=True) if pair[0] != pair[1]]
    assert differing == [(ITEM_RULE, NAIVE_ITEM_RULE)]


async def test_the_wording_arm_reaches_the_prompt_from_the_record(monkeypatch):
    prompts: list[str] = []
    monkeypatch.setattr(
        proposer,
        "get_llm_for_role",
        lambda _role: _ScriptedLLM('{"tracks": [{"artist": "A", "title": "T"}]}', prompts),
    )
    record = RequestRecord(arms=requested(PROPOSER_NAIVE_WORDING))

    await proposer.propose_tracks(PlanDecision(), _constraints(), record)

    assert NAIVE_ITEM_RULE in prompts[0]
    assert ITEM_RULE not in prompts[0]
    assert record.arms == {PROPOSER_NAIVE_WORDING: True}


async def test_without_the_arm_the_proposer_prompt_is_the_production_one(monkeypatch):
    prompts: list[str] = []
    monkeypatch.setattr(
        proposer,
        "get_llm_for_role",
        lambda _role: _ScriptedLLM('{"tracks": [{"artist": "A", "title": "T"}]}', prompts),
    )
    record = RequestRecord()

    await proposer.propose_tracks(PlanDecision(), _constraints(), record)

    assert ITEM_RULE in prompts[0]
    assert record.arms == {}


# --- arm 3: hints off ----------------------------------------------------------


def _seed() -> ResolvedArtist:
    return ResolvedArtist(
        query="Radiohead", resolved=True, artist_id=1, canonical_name="Radiohead"
    )


def _stub_hint_sources(monkeypatch) -> list[str]:
    """The four §5.1 sources, faked; the returned list records which ones ran."""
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


async def test_hints_off_runs_no_source(monkeypatch):
    calls = _stub_hint_sources(monkeypatch)
    record = RequestRecord(arms=requested(HINTS_OFF))

    result = await hints.gather_hints([_seed()], SESSION, set(), [], budget=0.3, record=record)

    assert result == []
    assert calls == []
    assert record.arms == {HINTS_OFF: True}


async def test_without_the_arm_the_fan_out_still_runs(monkeypatch):
    calls = _stub_hint_sources(monkeypatch)
    record = RequestRecord()

    result = await hints.gather_hints([_seed()], SESSION, set(), [], budget=0.3, record=record)

    assert [name for hint in result for name in hint.names] == ["Thom Yorke"]
    assert set(calls) == set(hints._SOURCES)
    assert record.arms == {}


async def test_hints_off_is_not_claimed_when_no_source_was_eligible(monkeypatch):
    """An unresolved seed makes every source ineligible, so the full pipeline
    gathers nothing either — a row claiming the ablation here would be a
    control row counted into the ablated cohort."""
    calls = _stub_hint_sources(monkeypatch)
    record = RequestRecord(arms=requested(HINTS_OFF))
    unresolved = ResolvedArtist(query="Obscure Band", resolved=False)

    result = await hints.gather_hints([unresolved], SESSION, set(), [], record=record)

    assert result == []
    assert calls == []
    assert record.arms == {HINTS_OFF: False}


async def test_the_hints_arm_reaches_the_fan_out_from_the_builder(db, monkeypatch, catalog):
    """The seam §15 names: the constraint builder is the only caller, so an arm
    it forgot to thread would be an ablation that never happened."""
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
# One section per store a request touches. What they share: the turn still runs
# and still answers, and every read still sees the real state — only the write
# is dropped, so repeated runs measure the pipeline instead of their own drift.


_PLAN_JSON = json.dumps({"action": "recommend", "flags": {}})


async def _run_v2(db, monkeypatch, session_id: str, constraints: ConstraintSet, record):
    """The real v2 tail — the LLM stages and the catalog/enrichment fan-outs are
    stubbed, so persistence, the funnel and the arm sites run for real.

    The pool always delivers, so the two frames below are reached only by a
    regression; they raise instead of faking, since a live provider call is the
    one thing a stubbed pipeline must never fall through to.
    """
    verified = [_candidate("Tame Impala", "Elephant"), _candidate("Portishead", "Roads")]

    async def propose(_plan, _constraints, _record=None):
        return ProposalBatch(
            tracks=[ProposedTrack(artist=c.artist, title=c.title) for c in verified],
            raw_count=len(verified),
            blocklisted=0,
            malformed=0,
        )

    async def discography(_focus, _session_id, _desired, *, blocklist, degraded):
        return await propose(None, None)

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        return VerificationBatch(
            candidates=verified,
            counts=VerificationCounts(strict_resolved=len(verified)),
        )

    async def enrich(_candidates, _db, _record=None):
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

    profile = UserProfile(session_id=session_id, profile_text="likes rock")
    db.add(profile)
    await db.flush()
    return await recommendation_service.generate_recommendations(
        profile, "recommend something", 5, session_id, db,
        plan=PlanDecision(), constraints=constraints, record=record,
    )


async def test_a_more_by_turn_does_not_claim_the_wording_arm(db, monkeypatch):
    """§5.3 routes to the discography and skips the proposer whole, so no
    prompt was ever built — the not-applicable case §15 has to represent."""
    focus = ResolvedArtist(
        query="Tame Impala", resolved=True, artist_id=3, canonical_name="Tame Impala"
    )
    record = RequestRecord(arms=requested(PROPOSER_NAIVE_WORDING))

    result = await _run_v2(db, monkeypatch, "arms-more-by", _constraints(focus), record)

    assert result["items"]
    assert record.arms == {PROPOSER_NAIVE_WORDING: False}


async def test_no_persist_keeps_the_user_message_out_of_the_history(db, monkeypatch):
    """The turn's first write, and the one the NEXT run would read back as
    planner context (spec §3)."""
    monkeypatch.setattr(planner, "get_llm_for_role", lambda _role: _ScriptedLLM(_PLAN_JSON))
    record = RequestRecord(arms=requested(NO_PERSIST))

    decision = await planner.plan(SESSION, "me recomenda algo", db, record)

    assert decision.action == "recommend"
    assert await _count(db, Message) == 0
    assert record.arms == {NO_PERSIST: True}


async def test_without_the_switch_the_user_message_is_persisted(db, monkeypatch):
    monkeypatch.setattr(planner, "get_llm_for_role", lambda _role: _ScriptedLLM(_PLAN_JSON))
    record = RequestRecord()

    await planner.plan(SESSION, "me recomenda algo", db, record)

    assert await _count(db, Message) == 1


async def test_no_persist_writes_no_recommendation_rows(db, monkeypatch):
    """These rows ARE the active blocklist and the exposure counts, so a
    campaign that wrote them would watch its own drift instead of the
    pipeline."""
    record = RequestRecord(arms=requested(NO_PERSIST))

    result = await _run_v2(db, monkeypatch, "arms-no-persist", _constraints(), record)

    assert result["items"]  # the listener is still answered
    assert await _count(db, Recommendation) == 0
    assert await _count(db, Message) == 0
    # A persist that never ran is not a fast persist: §14 reads these timings.
    assert "persist" not in record.timings
    assert record.arms == {NO_PERSIST: True}


async def test_without_the_switch_the_recommendation_rows_are_written(db, monkeypatch):
    record = RequestRecord()

    result = await _run_v2(db, monkeypatch, "arms-persist", _constraints(), record)

    assert await _count(db, Recommendation) == len(result["items"])
    assert await _count(db, Message) == 1
    assert "persist" in record.timings


async def test_the_blocklist_is_still_read_under_no_persist(db, monkeypatch):
    """Only writes are suppressed. A run that also stopped reading would report
    a seen filter that is not the pipeline's."""
    constraints = _constraints(blocklist={track_key("Tame Impala", "Elephant")})
    record = RequestRecord(arms=requested(NO_PERSIST))

    result = await _run_v2(db, monkeypatch, "arms-read", constraints, record)

    assert record.funnel["post_seen_filter"] == 1
    assert [item["title"] for item in result["items"]] == ["Roads"]


async def test_no_persist_writes_no_assistant_message_on_a_non_recommend_action(db):
    """The route's §3.2 branches — the clarifying question, the profile
    confirmation, the chitchat reply — all answer through one write."""
    record = RequestRecord(arms=requested(NO_PERSIST))

    result = await recommendations._reply(
        MemoryService(db), db, SESSION, "qual estilo?", record
    )

    assert result["summary"] == "qual estilo?"
    assert await _count(db, Message) == 0
    assert record.arms == {NO_PERSIST: True}


async def test_without_the_switch_the_assistant_message_is_persisted(db):
    record = RequestRecord()

    await recommendations._reply(MemoryService(db), db, SESSION, "qual estilo?", record)

    assert await _count(db, Message) == 1


class _JsonLLM:
    def __init__(self, payload: dict):
        self._payload = payload

    async def generate_json(self, _messages, temperature) -> dict:
        return self._payload


def _stub_profile_llm(monkeypatch) -> None:
    monkeypatch.setattr(
        profile_service,
        "get_llm_for_role",
        lambda _role: _JsonLLM(
            {
                "profile_text": "now likes jazz",
                "display_text": "jazz",
                "taste_features": {"genres": ["jazz"]},
            }
        ),
    )


async def _stored_profile_text(db) -> str:
    """The profile as the DB holds it. The rollback is what closing the
    request's session does to work that was never committed."""
    await db.rollback()
    profile = await profile_service.get_profile(db, SESSION)
    return profile.profile_text


async def test_no_persist_leaves_the_profile_rewrite_uncommitted(db, monkeypatch):
    """The profile is the state the campaign measures against: a rewrite
    landing mid-run changes the input of every prompt after it."""
    _stub_profile_llm(monkeypatch)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.commit()
    record = RequestRecord(arms=requested(NO_PERSIST))

    updated = await profile_service.update_from_feedback(
        db, SESSION, "curto jazz", "curto jazz", record
    )

    assert updated is not None  # the turn still answers with the confirmation
    assert await _stored_profile_text(db) == "likes rock"
    assert record.arms == {NO_PERSIST: True}


async def test_without_the_switch_the_profile_rewrite_is_committed(db, monkeypatch):
    _stub_profile_llm(monkeypatch)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.commit()

    await profile_service.update_from_feedback(
        db, SESSION, "curto jazz", "curto jazz", RequestRecord()
    )

    assert await _stored_profile_text(db) == "now likes jazz"


ENRICH_ARTIST, ENRICH_TITLE = "Radiohead", "Idioteque"
ENRICH_KEY = track_key(ENRICH_ARTIST, ENRICH_TITLE)


def _stub_cascade(monkeypatch, payload: dict | None) -> None:
    """The four §9 sources, faked to one payload — the cache read and write
    around them stay real, which is what these tests are about."""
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
            "record": {**enrichment_v2._empty_record(), "genres": ["Cached"]},
            "provenance": {"genres": "musicbrainz"},
        },
        updated_at=datetime.now(timezone.utc) - timedelta(days=365),
    )


async def test_no_persist_writes_no_enrichment_cache_row(db, monkeypatch):
    """Caching what this run fetched would make the next repetition a cache
    hit, so the enrichment timings the arms are compared on would measure the
    campaign's own warm-up."""
    _stub_cascade(monkeypatch, {"genres": ["Art Rock"]})
    candidate = _enrich_candidate()
    record = RequestRecord(arms=requested(NO_PERSIST))

    await enrichment_v2.enrich_candidates([candidate], db, record)

    assert candidate.genres == ["Art Rock"]  # this run is still enriched
    assert await _count(db, EnrichmentCache) == 0
    assert record.arms == {NO_PERSIST: True}


async def test_without_the_switch_the_enrichment_cache_row_is_written(db, monkeypatch):
    _stub_cascade(monkeypatch, {"genres": ["Art Rock"]})

    await enrichment_v2.enrich_candidates([_enrich_candidate()], db, RequestRecord())

    assert await _count(db, EnrichmentCache) == 1


async def test_no_persist_spawns_no_background_refresh(db, monkeypatch):
    """The one write that survives an uncommitted session: the refresh opens
    its own and commits there."""
    spawned: list[tuple] = []
    monkeypatch.setattr(enrichment_v2, "_spawn_refresh", lambda *args: spawned.append(args))
    _stub_cascade(monkeypatch, None)
    db.add(_stale_row())
    await db.flush()
    record = RequestRecord(arms=requested(NO_PERSIST))

    candidate = _enrich_candidate()
    await enrichment_v2.enrich_candidates([candidate], db, record)

    assert spawned == []
    assert candidate.genres == ["Cached"]  # the stale hit still serves
    assert record.funnel["enrich_cache_stale"] == 1


async def test_without_the_switch_a_stale_hit_still_refreshes(db, monkeypatch):
    spawned: list[tuple] = []
    monkeypatch.setattr(enrichment_v2, "_spawn_refresh", lambda *args: spawned.append(args))
    _stub_cascade(monkeypatch, None)
    db.add(_stale_row())
    await db.flush()

    await enrichment_v2.enrich_candidates([_enrich_candidate()], db, RequestRecord())

    assert spawned == [(ENRICH_KEY, ENRICH_ARTIST, ENRICH_TITLE)]
