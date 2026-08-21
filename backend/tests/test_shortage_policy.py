"""§12 shortage policy over the real _respond_v2 (OWNER-6/7/8): band
classification, both ranked=0 paths, the more_by three-cause discriminator,
the TOPUP_LANE_ENABLED flag, degradation fallbacks, delivery warns — and the
never-pad invariant (delivered ≤ ranked) throughout.
"""
import logging

import pytest

from app.catalog.mb_lookup import MusicBrainzUnavailable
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
    ResolvedSong,
    ResponderDirectives,
)
from app.services.memory_service import MemoryService
from app.services.output_validation import RepairedPick
from app.services.planner import PlanDecision
from app.services.proposer import ProposalBatch, ProposedTrack, ProposerFailure
from app.services.request_telemetry import RequestRecord
from app.services.responder import ResponderFailure


def _candidate(artist: str, title: str, genres: list[str] | None = None) -> CandidateTrack:
    return CandidateTrack(
        source="deezer",
        source_id=f"{artist}:{title}",
        title=title,
        artist=artist,
        genres=list(genres or []),
    )


def _constraints(
    focus: ResolvedArtist | None = None,
    seed_artists: list[ResolvedArtist] | None = None,
    seed_songs: list[ResolvedSong] | None = None,
) -> ConstraintSet:
    return ConstraintSet(
        grounding=GroundingContext(
            seed_artists=list(seed_artists or []),
            seed_songs=list(seed_songs or []),
            hints=[],
        ),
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


def _proposal_batch(*tracks: ProposedTrack) -> ProposalBatch:
    """A clean proposer answer: nothing was dropped on the way out."""
    return ProposalBatch(
        tracks=list(tracks), raw_count=len(tracks), blocklisted=0, malformed=0
    )


def _funnel(ranked: int, proposed: int = 30, verified: int | None = None,
            post_seen: int | None = None, search_error: int = 0,
            no_preview: int = 0, invalid_id: int = 0,
            unique: int | None = None) -> dict[str, int]:
    """`verified` is `strict_resolved` — per PROPOSAL, drops included.
    `unique` is what the verifier actually delivered after its own drops and
    its cross-script dedup; it defaults to the no-duplicate case so only the
    tests that care about duplicate proposals have to state it."""
    verified = ranked if verified is None else verified
    unique = verified - no_preview - invalid_id if unique is None else unique
    post_seen = unique if post_seen is None else post_seen
    return {
        "proposed": proposed,
        "strict_resolved": verified,
        "verified_unique": unique,
        "dropped_no_preview": no_preview,
        "dropped_invalid_source_id": invalid_id,
        "post_seen_filter": post_seen,
        "post_gates": ranked,
        "ranked": ranked,
        "search_error": search_error,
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
                          *, focus_artist=None, novelty=False, profile=None,
                          shortage=None, record=None):
            self.respond_calls.append({
                "pool": list(pool),
                "k_deliver": k_deliver,
                "focus_artist": focus_artist,
                # The builder's §5.10 decision, not the raw flag — recorded so a
                # regression that hands the responder `flags.wants_novelty` again
                # is visible here.
                "novelty": novelty,
                # §13/OWNER-14 listener taste, display names.
                "profile": profile,
                "shortage": shortage,
            })
            if isinstance(self.payload, Exception):
                raise self.payload
            return self.payload

        async def respond_no_candidates(
            user_message, facts, *, technical_failure=False, record=None
        ):
            self.no_candidates_calls.append({
                "facts": list(facts),
                "technical_failure": technical_failure,
            })
            if isinstance(self.payload, Exception):
                raise self.payload
            # The real mode returns the usable message itself (a blank one
            # raises inside the responder, never reaching this caller).
            return self.payload["message"]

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
    # The gated batch is the pool itself here: these cases are about the §12
    # bands, not about the pool being a slice of a wider batch (that binding is
    # pinned in test_output_validation.py).
    return await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), constraints, pool, limit,
        gate_batch=pool, record=RequestRecord(funnel=funnel),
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


async def test_the_listener_profile_reaches_the_responder(monkeypatch):
    """§13/OWNER-14: the builder's display-name copy travels to the reply
    writer. What the prompt does with it is test_prompt_contents' table; that
    it gets there at all is only visible here."""
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    constraints = _constraints()
    constraints.responder = ResponderDirectives(
        profile_genres=["j-rock"], profile_core_artists=["Ave Mujica"]
    )

    await _run(constraints, _pool(12), _funnel(12))

    assert fake.respond_calls[0]["profile"] is constraints.responder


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
    """The line describes the SAMPLE this turn drew, not the artist's catalog:
    `proposed` is a bounded discography sample, so for a prolific artist a claim
    about everything we can find would be a sampling policy dressed up as a
    search result."""
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    facts = recommendation_service._no_candidate_facts(
        _constraints(focus=focus),
        _funnel(0, proposed=30, verified=12, post_seen=0),
    )
    assert facts == [
        "You have already heard all of the Björk tracks we pulled up this "
        "session; nothing new was left to recommend."
    ]
    assert "that we can find" not in facts[0]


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


# --- technical failures are never dressed up as the listener's fault ------------
#
# Two ways the pipeline can come back empty through no fault of the request:
# the proposer never answered, and every catalog lookup errored. Both used to
# reach the listener as "nothing matched, broaden your request".


def test_proposer_failure_cause_replaces_the_zero_proposal_shortage():
    funnel = recommendation_service._proposer_failure_counts()
    cause = recommendation_service._pipeline_cause(_constraints(), funnel)
    assert "technical problem" in cause
    assert "0 suggested tracks" not in cause


def test_total_catalog_outage_cause_replaces_the_verification_shortage():
    funnel = _funnel(0, proposed=8, verified=0, search_error=8)
    cause = recommendation_service._pipeline_cause(_constraints(), funnel)
    assert cause == (
        "All 8 catalog lookups failed with a technical error, so none of the "
        "suggested tracks could be checked."
    )


def test_partial_catalog_outage_keeps_the_normal_verification_cause():
    # 3 of 8 lookups errored; the other 5 searched fine and found nothing —
    # that IS a real shortage and must still be reported as one.
    funnel = _funnel(0, proposed=8, verified=0, search_error=3)
    assert recommendation_service._pipeline_cause(_constraints(), funnel) == (
        "None of the 8 suggested tracks could be verified as playable in the "
        "music catalogs."
    )


def test_focus_total_catalog_outage_cause():
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    facts = recommendation_service._no_candidate_facts(
        _constraints(focus=focus), _funnel(0, proposed=30, verified=0, search_error=30)
    )
    assert facts == [
        "All 30 catalog lookups for Björk's recordings failed with a technical "
        "error, so nothing could be checked."
    ]


def test_focus_partial_catalog_outage_keeps_the_verification_cause():
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    cause = recommendation_service._focus_cause(
        focus, _funnel(0, proposed=30, verified=0, search_error=11)
    )
    assert cause == (
        "None of Björk's 30 sampled recordings could be verified as playable "
        "in the music catalogs."
    )


async def test_total_outage_calls_the_responder_in_technical_mode(monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    result = await _run(
        _constraints(), [], _funnel(0, proposed=8, verified=0, search_error=8)
    )
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    assert any("failed with a technical error" in fact for fact in call["facts"])
    assert result.summary == "deu ruim aqui"


async def test_partial_outage_stays_in_the_normal_no_candidates_mode(monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "nada encontrado", "picks": []})
    await _run(_constraints(), [], _funnel(0, proposed=8, verified=0, search_error=3))
    assert fake.no_candidates_calls[0]["technical_failure"] is False


async def test_technical_failure_fallback_asks_for_a_retry_not_a_broader_request(monkeypatch):
    _FakeResponder(monkeypatch, ResponderFailure("provider_error"))
    result = await _run(
        _constraints(), [], _funnel(0, proposed=8, verified=0, search_error=8)
    )
    assert result.counts == {"delivered": 0, "responder_fallback": 1}
    assert "technical problem" in result.summary
    assert result.summary.endswith("Please try the same request again in a moment.")
    assert "broaden" not in result.summary


async def test_proposer_failure_reports_its_own_funnel_counter(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "problema técnico", "picks": []})

    async def propose(_plan, _constraints, record=None):
        raise ProposerFailure("provider_error")

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        raise AssertionError("verification must not run without proposals")

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    profile = UserProfile(session_id="proposer-down", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        profile, "recommend something", 5, "proposer-down", db,
        plan=PlanDecision(), constraints=_constraints(),
    )

    assert result["items"] == []
    assert result["summary"] == "problema técnico"
    counts = result["verification_counts"]
    assert counts["proposer_failed"] == 1
    assert (counts["proposed"], counts["ranked"], counts["delivered"]) == (0, 0, 0)
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    assert not any("0 suggested tracks" in fact for fact in call["facts"])
    assert any("technical problem" in fact for fact in call["facts"])


# --- verifier drops are never folded into the seen filter's cause ---------------
#
# `strict_resolved` counts matches BEFORE the verifier discards the unplayable
# ones, so an all-dropped batch used to reach the listener as "you have already
# heard these" — a history they never had.
#
# The drop line itself quotes no match count. It only ever fires with
# `verified_unique == 0`, so the only per-track number it could state is zero;
# `strict_resolved` is per PROPOSAL and would over-count a track the proposer
# named twice. Everything the line does state — suggested tracks and the
# verifier's own drop tallies — is in proposal units.


def test_verifier_drop_cause_wins_over_the_seen_filter_cause():
    funnel = _funnel(0, proposed=10, verified=4, post_seen=0, no_preview=3, invalid_id=1)
    assert recommendation_service._pipeline_cause(_constraints(), funnel) == (
        "None of the 10 suggested tracks came back usable: 3 had no playable "
        "link or preview, 1 had no usable catalog id."
    )


def test_verifier_drop_cause_quotes_no_track_count_for_duplicate_proposals():
    """The proposer named one track twice and it had no preview: both proposals
    matched and both were dropped. Quoting `strict_resolved` claimed two matched
    tracks where there was one, and quoting `verified_unique` here could only
    ever say zero — so the line counts proposals or nothing at all."""
    funnel = _funnel(0, proposed=2, verified=2, unique=0, no_preview=2, post_seen=0)
    assert recommendation_service._pipeline_cause(_constraints(), funnel) == (
        "None of the 2 suggested tracks came back usable: 2 had no playable "
        "link or preview."
    )


def test_seen_filter_cause_counts_only_the_matches_that_reached_it():
    # 2 of the 6 matches never reached the seen filter; the other 4 did and are
    # the only ones the listener can have already heard.
    funnel = _funnel(0, proposed=10, verified=6, post_seen=0, no_preview=2)
    assert recommendation_service._pipeline_cause(_constraints(), funnel) == (
        "All 4 verified track(s) had already been recommended or heard."
    )


def test_seen_filter_cause_counts_unique_tracks_not_proposals():
    """The proposer named one track twice (natively and romanized); the
    verifier matched both proposals and deduped them into a single candidate.
    Saying two tracks were already heard invents a track."""
    funnel = _funnel(0, proposed=2, verified=2, unique=1, post_seen=0)
    assert recommendation_service._pipeline_cause(_constraints(), funnel) == (
        "All 1 verified track(s) had already been recommended or heard."
    )


def test_gate_cause_counts_unique_tracks_not_proposals():
    funnel = _funnel(0, proposed=2, verified=2, unique=1, post_seen=1)
    assert recommendation_service._pipeline_cause(_constraints(), funnel) == (
        "All 1 verified track(s) were removed by the request's filters."
    )


def test_focus_verifier_drop_cause_wins_over_the_heard_them_all_cause():
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    cause = recommendation_service._focus_cause(
        focus, _funnel(0, proposed=30, verified=5, post_seen=0, no_preview=5)
    )
    assert cause == (
        "None of Björk's 30 sampled recordings came back usable: 5 had no "
        "playable link or preview."
    )


def test_focus_verifier_drop_cause_quotes_no_track_count_for_duplicates():
    """The more_by twin of the duplicate-proposal case above."""
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    cause = recommendation_service._focus_cause(
        focus, _funnel(0, proposed=2, verified=2, unique=0, no_preview=2, post_seen=0)
    )
    assert cause == (
        "None of Björk's 2 sampled recordings came back usable: 2 had no "
        "playable link or preview."
    )


async def test_verifier_drop_cause_is_not_a_technical_failure(monkeypatch):
    # Undeliverable matches are a real (honest) dead end, not an outage: the
    # listener may still be asked to refine.
    fake = _FakeResponder(monkeypatch, {"message": "nada tocável", "picks": []})
    await _run(
        _constraints(),
        [],
        _funnel(0, proposed=10, verified=4, post_seen=0, no_preview=4),
    )
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is False
    assert any("came back usable" in fact for fact in call["facts"])
    assert not any("already been recommended" in fact for fact in call["facts"])


# --- an MB outage is our failure, never an unknown artist -----------------------


def _unresolved(query: str, *, lookup_failed: bool) -> ResolvedArtist:
    return ResolvedArtist(query=query, resolved=False, lookup_failed=lookup_failed)


def test_focus_mb_outage_cause_replaces_the_artist_not_found_cause():
    cause = recommendation_service._focus_cause(
        _unresolved("Björk", lookup_failed=True), _funnel(0, proposed=0, verified=0)
    )
    assert cause == (
        'Looking up "Björk" in our music database failed with a technical '
        "error, so that artist's catalog was never checked."
    )


def test_focus_genuinely_unknown_artist_keeps_the_not_found_cause():
    assert recommendation_service._focus_cause(
        _unresolved("Ghost Band", lookup_failed=False), _funnel(0, proposed=0, verified=0)
    ) == 'The artist "Ghost Band" could not be found in our music database.'


async def test_focus_mb_outage_calls_the_responder_in_technical_mode(monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    constraints = _constraints(focus=_unresolved("Björk", lookup_failed=True))
    constraints.degraded = ["mb_unavailable", "seed_unresolved:Björk"]
    await _run(constraints, [], _funnel(0, proposed=0, verified=0))
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    assert not any("could not be found" in fact for fact in call["facts"])


async def test_seed_mb_outage_calls_the_responder_in_technical_mode(monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    constraints = _constraints(seed_artists=[_unresolved("Björk", lookup_failed=True)])
    constraints.degraded = ["mb_unavailable", "seed_unresolved:Björk"]
    await _run(constraints, [], _funnel(0, proposed=30, verified=0))
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    assert any("never properly grounded" in fact for fact in call["facts"])
    assert any('"Björk" was never looked up' in fact for fact in call["facts"])
    assert not any("could not be found in our data" in fact for fact in call["facts"])


async def test_genuinely_unknown_seed_stays_in_the_normal_no_candidates_mode(monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "nada encontrado", "picks": []})
    constraints = _constraints(
        seed_artists=[_unresolved("Ghost Band", lookup_failed=False)]
    )
    constraints.degraded = ["seed_unresolved:Ghost Band"]
    await _run(constraints, [], _funnel(0, proposed=30, verified=0))
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is False
    assert any(
        '"Ghost Band" could not be found in our data' in fact for fact in call["facts"]
    )


def test_a_failed_song_lookup_never_relabels_a_same_named_artist():
    """Name collision: the SONG "Björk" was never looked up, the ARTIST "Björk"
    was and is genuinely absent. Matching references by bare display name gave
    both the same (wrong for one of them) cause line."""
    constraints = _constraints(
        seed_artists=[_unresolved("Björk", lookup_failed=False)],
        seed_songs=[
            ResolvedSong(
                query_artist=None, query_title="Björk", resolved=False,
                lookup_failed=True,
            )
        ],
    )
    facts = recommendation_service._no_candidate_facts(
        constraints, _funnel(0, proposed=30, verified=0)
    )
    assert facts[-2:] == [
        'The artist reference "Björk" could not be found in our data.',
        'The song reference "Björk" was never looked up: the query failed with a '
        "technical error, so nothing is known about it either way.",
    ]


def test_finish_v2_counts_only_the_reference_whose_lookup_failed():
    constraints = _constraints(
        seed_artists=[_unresolved("Björk", lookup_failed=False)],
        seed_songs=[
            ResolvedSong(
                query_artist=None, query_title="Björk", resolved=False,
                lookup_failed=True,
            )
        ],
    )
    assert recommendation_service._failed_lookup_count(constraints) == 1


def test_a_resolved_seed_keeps_a_failed_lookup_out_of_the_technical_mode():
    # Still grounded, still genuinely searched: the shortage is real and the
    # refinement question is appropriate. Only the failed reference's own fact
    # line changes.
    constraints = _constraints(seed_artists=[
        ResolvedArtist(query="Portishead", resolved=True, canonical_name="Portishead"),
        _unresolved("Björk", lookup_failed=True),
    ])
    assert recommendation_service._technical_failure(
        constraints, _funnel(0, proposed=30, verified=0)
    ) is False


def test_song_seed_lookup_failure_is_a_resolution_outage():
    constraints = _constraints(seed_songs=[
        ResolvedSong(
            query_artist=None, query_title="Hyperballad", resolved=False,
            lookup_failed=True,
        )
    ])
    assert recommendation_service._resolution_outage(constraints) is True


async def test_discography_outage_is_not_an_artist_without_recordings(db, monkeypatch):
    """The more_by branch's own outage: the artist canonicalized fine, then the
    discography query never ran. An empty proposal list here used to read as
    "we found no recordings by this artist" — a search result we never got."""
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    focus = ResolvedArtist(
        query="Björk", resolved=True, canonical_name="Björk", artist_id=1
    )

    async def unavailable(_focus, _session_id, _limit, *, blocklist, degraded):
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", unavailable)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    constraints = _constraints(focus=focus)
    profile = UserProfile(session_id="discography-down", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        profile, "more by Björk", 5, "discography-down", db,
        plan=PlanDecision(), constraints=constraints,
    )

    assert focus.lookup_failed is True
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    assert call["facts"] == [
        'Looking up "Björk" in our music database failed with a technical error, '
        "so that artist's catalog was never checked."
    ]
    counts = result["verification_counts"]
    assert counts["seed_lookup_failed"] == 1
    assert counts["degraded_mb_unavailable"] == 1


async def test_finish_v2_counts_failed_seed_lookups(db, monkeypatch):
    _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    constraints = _constraints(seed_artists=[_unresolved("Björk", lookup_failed=True)])
    profile = UserProfile(session_id="lookup-failed", profile_text="likes rock")
    db.add(profile)
    await db.flush()

    pool = _pool(2)
    result = await recommendation_service._finish_v2(
        "recommend something", PlanDecision(), constraints, pool,
        5, {}, MemoryService(db), "lookup-failed", db, gate_batch=pool,
        record=RequestRecord(funnel=_funnel(2)),
    )

    assert result["verification_counts"]["seed_lookup_failed"] == 1


# --- a model that proposed nothing is a dead end, not a verification failure -----


def test_zero_proposals_cause_never_claims_verification_ran():
    cause = recommendation_service._pipeline_cause(
        _constraints(), _funnel(0, proposed=0, verified=0)
    )
    assert cause == "No track suggestions at all were produced for this request."
    assert "0 suggested tracks" not in cause


def test_a_fully_cleaned_proposal_list_is_not_reported_as_silence():
    """The model suggested tracks and cleaning dropped every one — the opposite
    statement from "nothing was suggested", and the only one that tells the
    listener their own history is what emptied the list."""
    funnel = _funnel(0, proposed=0, verified=0)
    funnel.update({"proposer_raw": 12, "proposer_blocklisted": 10, "proposer_malformed": 2})
    assert recommendation_service._pipeline_cause(_constraints(), funnel) == (
        "12 track suggestion(s) were produced, but none survived our checks: "
        "10 had already been recommended to you, 2 came back malformed."
    )


def test_a_cleaned_to_zero_list_names_only_the_reasons_that_fired():
    funnel = _funnel(0, proposed=0, verified=0)
    funnel.update({"proposer_raw": 5, "proposer_blocklisted": 5})
    assert recommendation_service._pipeline_cause(_constraints(), funnel) == (
        "5 track suggestion(s) were produced, but none survived our checks: "
        "5 had already been recommended to you."
    )


async def test_cleaned_to_zero_reaches_the_responder_as_its_own_cause(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "tudo já tocado", "picks": []})

    async def propose(_plan, _constraints, record=None):
        return ProposalBatch(tracks=[], raw_count=4, blocklisted=4, malformed=0)

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    profile = UserProfile(session_id="cleaned-to-zero", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        profile, "recommend something", 5, "cleaned-to-zero", db,
        plan=PlanDecision(), constraints=_constraints(),
    )

    counts = result["verification_counts"]
    assert (counts["proposed"], counts["proposer_raw"], counts["proposer_blocklisted"]) == (0, 4, 4)
    assert "proposer_malformed" not in counts  # omit-when-zero
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is False  # an honest dead end, not an outage
    assert any("none survived our checks" in fact for fact in call["facts"])
    assert not any("No track suggestions at all" in fact for fact in call["facts"])


async def test_zero_proposals_is_not_a_technical_failure(monkeypatch):
    # The model answered; it simply had nothing for this request. That is an
    # honest dead end, so the reply stays in the refinement mode.
    fake = _FakeResponder(monkeypatch, {"message": "nada dessa vez", "picks": []})
    await _run(_constraints(), [], _funnel(0, proposed=0, verified=0))
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is False
    assert any("No track suggestions at all" in fact for fact in call["facts"])


def test_focus_zero_recordings_keeps_its_own_discography_cause():
    # `artist_id` is what makes this the MB-resolved focus: the listing ran and
    # came back empty. Without it nothing would have been listed at all, which
    # is now its own cause (see below).
    focus = ResolvedArtist(
        query="Björk", resolved=True, canonical_name="Björk", artist_id=1
    )
    assert recommendation_service._focus_cause(
        focus, _funnel(0, proposed=0, verified=0)
    ) == "We found no recordings by Björk in our music database."


def test_a_focus_grounded_outside_mb_gets_its_own_cause():
    """Resolved by the Last.fm tag rescue, so there is no MB row to list a
    discography from. Distinct from both zero-recording lines and from the
    technical-failure line: nothing failed, and nothing was searched."""
    focus = ResolvedArtist(
        query="Sobs", resolved=True, canonical_name="Sobs", mb_absent=True
    )
    cause = recommendation_service._focus_cause(
        focus, _funnel(0, proposed=0, verified=0)
    )
    assert cause == (
        "We could not look up Sobs's full catalog: our music database has no "
        "entry for that artist, so their recordings were never listed."
    )
    assert "no recordings" not in cause
    assert "could not be found" not in cause  # the artist is known, our index is not
    assert "technical error" not in cause


async def test_finish_v2_marks_a_focus_we_could_not_list(db, monkeypatch):
    """§15 marker for the same state, omitted when it does not apply."""
    _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    focus = ResolvedArtist(
        query="Sobs", resolved=True, canonical_name="Sobs", mb_absent=True
    )
    profile = UserProfile(session_id="unindexed-focus", profile_text="likes rock")
    db.add(profile)
    await db.flush()

    result = await recommendation_service._finish_v2(
        "more by Sobs", PlanDecision(), _constraints(focus=focus), [],
        5, {}, MemoryService(db), "unindexed-focus", db, gate_batch=[],
        record=RequestRecord(funnel=_funnel(0, proposed=0, verified=0)),
    )

    counts = result["verification_counts"]
    assert counts["focus_not_indexed"] == 1
    assert "seed_lookup_failed" not in counts  # nothing failed to answer


async def test_a_served_fallback_names_its_source_instead_of_the_marker(db, monkeypatch):
    """§15 for the same unindexed focus once a non-MB source listed it: the
    funnel names the source that served, and the not-indexed marker is gone —
    the artist's tracks were read, just not from our own database."""
    _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    focus = ResolvedArtist(
        query="Sobs", resolved=True, canonical_name="Sobs", mb_absent=True
    )

    async def sample(_focus, _session_id, _limit, *, blocklist, degraded):
        return ProposalBatch(
            tracks=[ProposedTrack(artist="Sobs", title="Telltale Signs")],
            raw_count=40, blocklisted=39, malformed=0, fallback_source="lastfm",
        )

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", sample)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    profile = UserProfile(session_id="fallback-focus", profile_text="likes indie")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        profile, "more by Sobs", 5, "fallback-focus", db,
        plan=PlanDecision(), constraints=_constraints(focus=focus),
    )

    counts = result["verification_counts"]
    assert counts["discography_fallback_lastfm"] == 1
    assert "focus_not_indexed" not in counts


async def test_a_served_fallback_grounds_a_focus_mb_could_not(db, monkeypatch):
    """MB confirmed it has no entry and the tag rescue found nothing either, so
    the reference arrives unresolved — but a catalog just listed the artist's
    tracks, and the not-found line behind that listing would be false."""
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    focus = ResolvedArtist(query="Sobs", resolved=False, mb_absent=True)

    async def sample(_focus, _session_id, _limit, *, blocklist, degraded):
        return ProposalBatch(
            tracks=[], raw_count=40, blocklisted=40, malformed=0,
            fallback_source="lastfm",
        )

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", sample)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    profile = UserProfile(session_id="fallback-grounded", profile_text="likes indie")
    db.add(profile)
    await db.flush()
    await recommendation_service.generate_recommendations(
        profile, "more by Sobs", 5, "fallback-grounded", db,
        plan=PlanDecision(), constraints=_constraints(focus=focus),
    )

    assert focus.resolved is True
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is False
    assert call["facts"] == [
        "Our music database has no entry for Sobs, and you have already heard "
        "every track the other catalogs list for them."
    ]


async def test_an_unreachable_fallback_is_not_an_unknown_artist(db, monkeypatch):
    """The same unresolved focus with nothing listed because nothing answered.
    Blaming the reference here states a search we could not run, so the turn
    reports its own outage instead."""
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    focus = ResolvedArtist(query="Sobs", resolved=False, mb_absent=True)

    async def sample(_focus, _session_id, _limit, *, blocklist, degraded):
        degraded.append("lastfm_unavailable")
        return ProposalBatch(
            tracks=[], raw_count=0, blocklisted=0, malformed=0,
            fallback_unavailable=True,
        )

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", sample)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    profile = UserProfile(session_id="fallback-down", profile_text="likes indie")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        profile, "more by Sobs", 5, "fallback-down", db,
        plan=PlanDecision(), constraints=_constraints(focus=focus),
    )

    assert focus.resolved is False  # nothing listed it, so nothing grounded it
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    assert call["facts"] == [
        'Our music database has no entry for "Sobs", and the other music '
        "catalogs could not be reached, so that artist's recordings were never "
        "listed."
    ]
    counts = result["verification_counts"]
    assert counts["discography_unavailable"] == 1
    assert counts["degraded_lastfm_unavailable"] == 1
    # The prefix that means "a listing was served" must not pick this up.
    assert "focus_not_indexed" in counts


# --- §13 rejected everything: a zero delivery is never silent -------------------
#
# `repair_picks` can empty a non-empty ranked pool — the focus identity test has
# no gate counterpart, so a pool of other artists' tracks survives ranking and
# dies here. The turn used to keep the responder's recommendation message and
# deliver nothing behind it.


async def test_a_repair_that_delivers_nothing_reenters_the_no_candidates_path(
    monkeypatch,
):
    fake = _FakeResponder(
        monkeypatch,
        {"message": "here you go", "picks": [{"id": 1, "justification": "enjoy"}]},
    )
    focus = ResolvedArtist(
        query="Björk", resolved=True, canonical_name="Björk", artist_id=1
    )
    funnel = _funnel(3)
    pool = _pool(3)

    # Every ranked track is by someone else: the §13 focus invariant drops the
    # responder's pick and the backfill has nothing left to offer.
    result = await recommendation_service._respond_v2(
        "more by Björk", PlanDecision(), _constraints(focus=focus), pool, 5,
        gate_batch=pool, record=RequestRecord(funnel=funnel),
    )

    assert result.picks == []
    assert result.counts["delivered"] == 0
    assert funnel["validation_dropped_all"] == 1
    # The recommend-mode call happened and was answered — and the turn still
    # went on to explain itself instead of shipping that message with no picks.
    assert fake.respond_calls
    assert len(fake.no_candidates_calls) == 1
    assert fake.no_candidates_calls[0]["facts"] == [
        "The tracks the catalogs returned could not be confirmed as Björk's own "
        "recordings, so none of them were safe to recommend."
    ]
    assert fake.no_candidates_calls[0]["technical_failure"] is False


async def test_the_zero_repair_cause_names_the_stage_that_rejected_them(monkeypatch):
    """Off the focus branch the same emptiness comes from the exclusive-gate
    re-assertion. The filter line would name a stage that let these through,
    and the seen-filter line a history the listener does not have."""
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    constraints = _constraints()
    constraints.gates.genre_gate = ["metal"]
    pool = [
        _candidate("Artist 1", "Song 1", ["jazz"]),
        _candidate("Artist 2", "Song 2", ["jazz"]),
    ]

    result = await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), constraints, pool, 5,
        gate_batch=pool, record=RequestRecord(funnel=_funnel(2)),
    )

    assert result.counts["delivered"] == 0
    assert fake.no_candidates_calls[0]["facts"][-1] == (
        "Every ranked track failed our final delivery checks, so none of them "
        "could be recommended."
    )


async def test_a_delivering_repair_never_touches_the_no_candidates_path(monkeypatch):
    fake = _FakeResponder(
        monkeypatch,
        {"message": "here you go", "picks": [{"id": 1, "justification": "enjoy"}]},
    )
    funnel = _funnel(3)
    pool = _pool(3)

    result = await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), _constraints(), pool, 5,
        gate_batch=pool, record=RequestRecord(funnel=funnel),
    )

    assert result.counts["delivered"] == 3
    assert fake.no_candidates_calls == []
    assert "validation_dropped_all" not in funnel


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
    record = RequestRecord()
    with caplog.at_level(logging.WARNING, logger="app.services.recommendation_service"):
        counts = recommendation_service._warning_counts(picks, constraints, record)
    assert counts["novelty_overlap_warning"] == 1
    assert "novelty overlap" in caplog.text
    # §15 keeps the raw pair the 0/1 flag above discards.
    assert (record.novelty_overlap.overlapping, record.novelty_overlap.delivered) == (2, 3)


def test_novelty_overlap_warning_quiet_at_half_or_below():
    constraints = _constraints()
    constraints.ranker.novelty = True
    constraints.ranker_context.profile_genres = ["rock"]
    picks = [
        RepairedPick(candidate=_candidate("A", "1", ["rock"]), justification="j"),
        RepairedPick(candidate=_candidate("B", "2", ["jazz"]), justification="j"),
    ]
    record = RequestRecord()
    assert recommendation_service._warning_counts(picks, constraints, record) == {}
    # Measured on every novelty turn, warn or not.
    assert (record.novelty_overlap.overlapping, record.novelty_overlap.delivered) == (1, 2)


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
        counts = recommendation_service._warning_counts(
            picks, constraints, RequestRecord()
        )
    assert counts["unverified_claim_warning"] == 2
    assert "OWNER-3" in caplog.text


# --- provenance telemetry (§9/§15) ------------------------------------------


def test_weak_provenance_count_flags_fallback_sourced_picks():
    curated = _candidate("A", "1")
    curated.provenance = {"genres": "musicbrainz", "release_year": "deezer"}
    fallback_genre = _candidate("B", "2")
    fallback_genre.provenance = {"genres": "itunes", "country": "musicbrainz"}
    fallback_year = _candidate("C", "3")
    fallback_year.provenance = {"release_year": "catalog"}
    picks = [
        RepairedPick(candidate=curated, justification="j"),
        RepairedPick(candidate=fallback_genre, justification="j"),
        RepairedPick(candidate=fallback_year, justification="j"),
    ]
    assert recommendation_service._weak_provenance_count(picks) == 2


def test_weak_provenance_count_zero_when_no_picks_or_no_fallback():
    assert recommendation_service._weak_provenance_count([]) == 0
    curated = _candidate("A", "1")
    curated.provenance = {"genres": "musicbrainz"}
    assert recommendation_service._weak_provenance_count(
        [RepairedPick(candidate=curated, justification="j")]
    ) == 0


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
    assert recommendation_service._warning_counts(
        picks, constraints, RequestRecord()
    ) == {}


# --- both ranked=0 paths through generate_recommendations ----------------------


# --- degraded -> funnel merge (visibility pass) --------------------------------


async def test_finish_v2_folds_degraded_tags_into_funnel(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    constraints = _constraints()
    constraints.degraded = [
        "builder_timeout",
        "mb_unavailable",
        "mb_unavailable",
        "seed_unresolved:Obscure Band",
        "country_dropped:Atlantis",
    ]
    profile = UserProfile(session_id="degraded-fold", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    memory = MemoryService(db)

    pool = _pool(2)
    result = await recommendation_service._finish_v2(
        "recommend something", PlanDecision(), constraints, pool,
        5, {}, memory, "degraded-fold", db, gate_batch=pool,
        record=RequestRecord(funnel=_funnel(2)),
    )

    counts = result["verification_counts"]
    assert counts["degraded_builder_timeout"] == 1
    assert counts["degraded_mb_unavailable"] == 2
    assert counts["degraded_other"] == 2  # seed_unresolved + country_dropped, folded
    assert "degraded_hints_timeout" not in counts  # zero-count keys omitted
    assert "degraded_bio_timeout" not in counts
    assert fake.respond_calls  # sanity: the real respond path ran


async def test_finish_v2_omits_degraded_keys_when_none_present(db, monkeypatch):
    _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    constraints = _constraints()
    profile = UserProfile(session_id="degraded-empty", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    memory = MemoryService(db)

    pool = _pool(2)
    result = await recommendation_service._finish_v2(
        "recommend something", PlanDecision(), constraints, pool,
        5, {}, memory, "degraded-empty", db, gate_batch=pool,
        record=RequestRecord(funnel=_funnel(2)),
    )

    assert not any(key.startswith("degraded_") for key in result["verification_counts"])


async def test_zero_verified_early_path_routes_into_no_candidates(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "explained honestly", "picks": []})

    async def propose(_plan, _constraints, record=None):
        return _proposal_batch(ProposedTrack(artist="Radiohead", title="Idioteque"))

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        # hallucinated, not search_error: the catalogs answered and the track
        # simply is not there. An all-errored batch is the outage path below.
        return VerificationBatch(candidates=[], counts=VerificationCounts(hallucinated=1))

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
    assert fake.no_candidates_calls[0]["technical_failure"] is False


async def test_post_rank_zero_path_routes_into_no_candidates(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "filters ate it all", "picks": []})

    async def propose(_plan, _constraints, record=None):
        return _proposal_batch(ProposedTrack(artist="Radiohead", title="Idioteque"))

    async def verify(_proposals, _providers, *, per_name_limit, record=None):
        return VerificationBatch(
            candidates=[_candidate("Radiohead", "Idioteque")],
            counts=VerificationCounts(strict_resolved=1),
        )

    async def enrich(_candidates, _db, _record=None):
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
