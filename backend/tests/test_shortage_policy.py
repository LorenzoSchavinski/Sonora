"""§12 shortage policy over the real _respond_v2 (OWNER-6/7/8): band
classification, both ranked=0 paths, the more_by three-cause discriminator,
the TOPUP_LANE_ENABLED flag, degradation fallbacks, delivery warns — and the
never-pad invariant (delivered ≤ ranked) throughout.
"""
import logging

import pytest

from app.catalog.search.candidate import CandidateTrack
from app.models.profile import UserProfile
from app.services import recommendation_service
from app.services.candidate_roles import UNVERIFIED_COUNTRY, UNVERIFIED_GENRE
from app.services.catalog_verifier import VerificationBatch, VerificationCounts
from app.services.constraints.model import (
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
    ResolvedArtist,
)
from app.services.output_validation import RepairedPick
from app.services.planner import PlanDecision
from app.services.proposer import ProposedTrack
from app.services.responder import ResponderFailure


def _candidate(artist: str, title: str, genres: list[str] | None = None) -> CandidateTrack:
    return CandidateTrack(
        source="deezer",
        source_id=f"{artist}:{title}",
        title=title,
        artist=artist,
        genres=list(genres or []),
    )


def _constraints(focus: ResolvedArtist | None = None) -> ConstraintSet:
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
            active_blocklist=set(),
            profile_grounded_only=False,
            novelty_instruction=False,
            fresh_instruction=False,
        ),
    )


def _pool(n: int) -> list[CandidateTrack]:
    return [_candidate(f"Artist {i}", f"Song {i}") for i in range(1, n + 1)]


def _funnel(ranked: int, proposed: int = 30, verified: int | None = None,
            post_seen: int | None = None) -> dict[str, int]:
    verified = ranked if verified is None else verified
    post_seen = verified if post_seen is None else post_seen
    return {
        "proposed": proposed,
        "strict_resolved": verified,
        "post_seen_filter": post_seen,
        "post_gates": ranked,
        "ranked": ranked,
    }


class _FakeResponder:
    """Hand-rolled stand-in for the responder module: records both call modes
    and answers from a queue of payloads (an Exception entry raises)."""

    def __init__(self, monkeypatch, payload: object):
        self.payload = payload
        self.respond_calls: list[dict] = []
        self.no_candidates_calls: list[dict] = []
        responder_module = recommendation_service.responder

        async def respond(user_message, flags, grounding, pool, k_deliver,
                          *, focus_artist=None, shortage=None):
            self.respond_calls.append({
                "pool": list(pool),
                "k_deliver": k_deliver,
                "focus_artist": focus_artist,
                "shortage": shortage,
            })
            if isinstance(self.payload, Exception):
                raise self.payload
            return self.payload

        async def respond_no_candidates(user_message, facts):
            self.no_candidates_calls.append({"facts": list(facts)})
            if isinstance(self.payload, Exception):
                raise self.payload
            return self.payload

        monkeypatch.setattr(responder_module, "respond", respond)
        monkeypatch.setattr(
            responder_module, "respond_no_candidates", respond_no_candidates
        )


class _Flag:
    def __init__(self, enabled: bool):
        self.TOPUP_LANE_ENABLED = enabled


@pytest.fixture
def flag_off(monkeypatch):
    monkeypatch.setattr(recommendation_service, "get_settings", lambda: _Flag(False))


async def _run(constraints, pool, funnel, limit=5):
    return await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), constraints, pool, funnel, limit
    )


# --- band 0 ------------------------------------------------------------------


async def test_ranked_zero_calls_no_candidates_responder(monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "nada por aqui", "picks": []})
    result = await _run(_constraints(), [], _funnel(0, proposed=30, verified=0))
    assert result.summary == "nada por aqui"
    assert result.picks == []
    assert result.counts == {"delivered": 0}
    assert fake.respond_calls == []  # never the recommend mode
    facts = fake.no_candidates_calls[0]["facts"]
    assert any("None of the 30 suggested tracks" in fact for fact in facts)


async def test_ranked_zero_responder_failure_uses_english_fallback(monkeypatch):
    _FakeResponder(monkeypatch, ResponderFailure("provider_error"))
    result = await _run(_constraints(), [], _funnel(0, proposed=30, verified=0))
    assert result.picks == []
    assert result.counts == {"delivered": 0, "responder_fallback": 1}
    # Constraints/causes named, refinement asked — deterministic English.
    assert "could not find any tracks" in result.summary
    assert "None of the 30 suggested tracks" in result.summary
    assert result.summary.endswith("Could you broaden or adjust the request?")


# --- band 1-4 ----------------------------------------------------------------


async def test_shortage_band_sends_mandatory_facts_and_delivers_all_ranked(monkeypatch):
    fake = _FakeResponder(
        monkeypatch,
        {"message": "found a few", "picks": [{"id": 1, "justification": "you might like it"}]},
    )
    result = await _run(_constraints(), _pool(3), _funnel(3))
    call = fake.respond_calls[0]
    assert call["shortage"] is not None
    assert call["shortage"].found == 3
    assert any("Only 3 track(s)" in fact for fact in call["shortage"].facts)
    # Backfill completes to min(k_deliver, pool) — all ranked, never more.
    assert result.counts["delivered"] == 3
    assert result.counts["validation_backfill"] == 2
    assert result.summary == "found a few"


async def test_never_pads_beyond_ranked(monkeypatch):
    _FakeResponder(monkeypatch, {"message": "two only", "picks": []})
    result = await _run(_constraints(), _pool(2), _funnel(2))
    assert result.counts["delivered"] == 2  # ≤ ranked, despite k_deliver=5


async def test_no_shortage_when_ranked_covers_a_smaller_route_limit(monkeypatch, flag_off):
    # limit=3 → k_deliver=3: a pool of 4 fills the request, so claiming a
    # shortage of 4 against a target of 3 would be a false statement.
    fake = _FakeResponder(monkeypatch, {"message": "here are three", "picks": []})
    result = await _run(_constraints(), _pool(4), _funnel(4), limit=3)
    assert fake.respond_calls[0]["shortage"] is None
    assert fake.respond_calls[0]["k_deliver"] == 3
    assert result.counts["delivered"] == 3


async def test_shortage_band_focus_facts_are_focus_aware(monkeypatch):
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    await _run(_constraints(focus=focus), _pool(2), _funnel(2))
    facts = fake.respond_calls[0]["shortage"].facts
    assert facts == [
        "Only 2 track(s) by Björk could be verified as playable and passed the filters."
    ]


# --- band 5-11: top-up lane flag (OWNER-6) ------------------------------------


async def test_topup_band_flag_off_counts_skip_and_proceeds(monkeypatch, flag_off):
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    result = await _run(_constraints(), _pool(6), _funnel(6))
    assert result.counts["topup_skipped_disabled"] == 1
    assert fake.respond_calls[0]["shortage"] is None  # not a shortage band
    assert result.counts["delivered"] == 5  # normal delivery target


async def test_topup_band_flag_on_warns_not_implemented(monkeypatch, caplog):
    monkeypatch.setattr(recommendation_service, "get_settings", lambda: _Flag(True))
    _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    with caplog.at_level(logging.WARNING, logger="app.services.recommendation_service"):
        result = await _run(_constraints(), _pool(6), _funnel(6))
    assert "top-up lane is not implemented" in caplog.text
    assert "topup_skipped_disabled" not in result.counts


async def test_normal_band_has_no_topup_or_shortage(monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    result = await _run(_constraints(), _pool(12), _funnel(12))
    assert fake.respond_calls[0]["shortage"] is None
    assert "topup_skipped_disabled" not in result.counts
    assert result.counts["delivered"] == 5


# --- degradation (D6) ----------------------------------------------------------


async def test_responder_failure_backfills_with_english_fallback(monkeypatch):
    _FakeResponder(monkeypatch, ResponderFailure("unparseable_output"))
    result = await _run(_constraints(), _pool(3), _funnel(3))
    assert result.counts["responder_fallback"] == 1
    assert result.counts["delivered"] == 3
    # Picks come from ranking order with template justifications.
    assert [p.candidate.artist for p in result.picks] == ["Artist 1", "Artist 2", "Artist 3"]
    assert all(p.justification for p in result.picks)
    # English fallback message + §13 shortage sentence (delivered<k AND ranked<k).
    assert "We found 3 verified track(s)" in result.summary
    assert "Only 3 track(s) matched your request" in result.summary


async def test_responder_failure_normal_band_has_no_shortage_sentence(monkeypatch):
    _FakeResponder(monkeypatch, ResponderFailure("provider_error"))
    result = await _run(_constraints(), _pool(12), _funnel(12))
    assert result.counts["delivered"] == 5
    assert "Only" not in result.summary  # ranked ≥ k_deliver: sentence never fires


# --- more_by dead-end: three distinct causes (§5.3/§12) ------------------------


def test_more_by_cause_unresolved_artist():
    focus = ResolvedArtist(query="Ghost Band", resolved=False)
    facts = recommendation_service._no_candidate_facts(
        _constraints(focus=focus), _funnel(0, proposed=0, verified=0)
    )
    assert facts[0] == 'The artist "Ghost Band" could not be found in our music database.'


def test_more_by_cause_blocklist_emptied_discography():
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    facts = recommendation_service._no_candidate_facts(
        _constraints(focus=focus),
        _funnel(0, proposed=30, verified=12, post_seen=0),
    )
    assert facts == [
        "You have already heard most of Björk's tracks that we can find; "
        "nothing new was left to recommend."
    ]


def test_more_by_cause_none_verifiable():
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    facts = recommendation_service._no_candidate_facts(
        _constraints(focus=focus), _funnel(0, proposed=30, verified=0)
    )
    assert facts == [
        "None of Björk's 30 sampled recordings could be verified as playable "
        "in the music catalogs."
    ]


def test_more_by_causes_are_pairwise_distinct():
    focus_unresolved = ResolvedArtist(query="X", resolved=False)
    focus = ResolvedArtist(query="X", resolved=True, canonical_name="X")
    lines = {
        recommendation_service._focus_cause(focus_unresolved, _funnel(0, 0, 0)),
        recommendation_service._focus_cause(focus, _funnel(0, 30, 0)),
        recommendation_service._focus_cause(focus, _funnel(0, 30, 12, post_seen=0)),
    }
    assert len(lines) == 3


# --- delivery warns (§5.8, OWNER-3) --------------------------------------------


def test_novelty_overlap_warning_fires_over_half(caplog):
    constraints = _constraints()
    constraints.ranker.novelty = True
    constraints.ranker_context.profile_genres = ["rock"]
    picks = [
        RepairedPick(candidate=_candidate("A", "1", ["rock"]), justification="j"),
        RepairedPick(candidate=_candidate("B", "2", ["hard rock"]), justification="j"),
        RepairedPick(candidate=_candidate("C", "3", ["jazz"]), justification="j"),
    ]
    with caplog.at_level(logging.WARNING, logger="app.services.recommendation_service"):
        counts = recommendation_service._warning_counts(picks, constraints)
    assert counts["novelty_overlap_warning"] == 1
    assert "novelty overlap" in caplog.text


def test_novelty_overlap_warning_quiet_at_half_or_below():
    constraints = _constraints()
    constraints.ranker.novelty = True
    constraints.ranker_context.profile_genres = ["rock"]
    picks = [
        RepairedPick(candidate=_candidate("A", "1", ["rock"]), justification="j"),
        RepairedPick(candidate=_candidate("B", "2", ["jazz"]), justification="j"),
    ]
    assert recommendation_service._warning_counts(picks, constraints) == {}


def test_unverified_claim_warning_counts_gate_term_claims(caplog):
    constraints = _constraints()
    constraints.gates.genre_gate = ["metal"]
    constraints.gates.country_gate = ["BR"]
    genre_pick = _candidate("A", "1")
    genre_pick.roles = [UNVERIFIED_GENRE]
    country_pick = _candidate("B", "2")
    country_pick.roles = [UNVERIFIED_COUNTRY]
    honest_pick = _candidate("C", "3")
    honest_pick.roles = [UNVERIFIED_COUNTRY]
    picks = [
        RepairedPick(candidate=genre_pick, justification="A heavy metal track for you."),
        RepairedPick(candidate=country_pick, justification="Straight from BR's scene."),
        # "vibrant" contains "br" but not as a word — must not count.
        RepairedPick(candidate=honest_pick, justification="A vibrant track you might enjoy."),
    ]
    with caplog.at_level(logging.WARNING, logger="app.services.recommendation_service"):
        counts = recommendation_service._warning_counts(picks, constraints)
    assert counts["unverified_claim_warning"] == 2
    assert "OWNER-3" in caplog.text


def test_unverified_claim_warning_ignores_genre_substrings():
    constraints = _constraints()
    constraints.gates.genre_gate = ["pop", "rap"]
    pick = _candidate("A", "1")
    pick.roles = [UNVERIFIED_GENRE]
    picks = [
        RepairedPick(
            candidate=pick,
            justification="A popular track wrapped in warm production.",
        )
    ]
    assert recommendation_service._warning_counts(picks, constraints) == {}


# --- both ranked=0 paths through generate_recommendations ----------------------


async def test_zero_verified_early_path_routes_into_no_candidates(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "explained honestly", "picks": []})

    async def propose(_plan, _constraints):
        return [ProposedTrack(artist="Radiohead", title="Idioteque")]

    async def verify(_proposals, _providers, *, per_name_limit):
        return VerificationBatch(candidates=[], counts=VerificationCounts(search_error=1))

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    profile = UserProfile(session_id="zero-early", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        profile, "recommend something", 5, "zero-early", db,
        plan=PlanDecision(), constraints=_constraints(),
    )

    assert result["summary"] == "explained honestly"
    assert result["items"] == []
    counts = result["verification_counts"]
    assert (counts["post_seen_filter"], counts["post_gates"], counts["ranked"]) == (0, 0, 0)
    assert counts["delivered"] == 0
    assert len(fake.no_candidates_calls) == 1


async def test_post_rank_zero_path_routes_into_no_candidates(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "filters ate it all", "picks": []})

    async def propose(_plan, _constraints):
        return [ProposedTrack(artist="Radiohead", title="Idioteque")]

    async def verify(_proposals, _providers, *, per_name_limit):
        return VerificationBatch(
            candidates=[_candidate("Radiohead", "Idioteque")],
            counts=VerificationCounts(strict_resolved=1),
        )

    async def enrich(_candidates, _db):
        return None

    def gates(candidates, _gates, _directives, _context):
        return [], {"exclude_genres": len(candidates)}

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)
    monkeypatch.setattr(recommendation_service, "enrich_candidates", enrich)
    monkeypatch.setattr(recommendation_service, "apply_gates", gates)

    profile = UserProfile(session_id="zero-post-rank", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        profile, "recommend something", 5, "zero-post-rank", db,
        plan=PlanDecision(), constraints=_constraints(),
    )

    assert result["summary"] == "filters ate it all"
    counts = result["verification_counts"]
    assert counts["post_seen_filter"] == 1
    assert (counts["post_gates"], counts["ranked"], counts["delivered"]) == (0, 0, 0)
    facts = fake.no_candidates_calls[0]["facts"]
    assert any("removed by the request's filters" in fact for fact in facts)
