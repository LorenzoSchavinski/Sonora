"""Shortage policy over the real _respond_v2: band classification, both
ranked=0 paths, the pipeline/focus cause tables, the top-up lane flag, and
degradation fallbacks.
"""
import logging

import pytest

from app.catalog.mb_lookup import MusicBrainzUnavailable
from app.catalog.search.candidate import CandidateTrack
from app.models.profile import LANGUAGES, UserProfile
from app.services import conversation_service, recommendation_service, shortage_causes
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
from app.services.output_validation import RepairedPick
from app.services.planner import PlanDecision
from app.services.proposer import ProposalBatch, ProposedTrack, ProposerFailure
from app.services.request_telemetry import RequestRecord
from app.services.responder import ResponderFailure
from tests._profile_helpers import ensure_user

Cause = shortage_causes.ShortageCause
# What the log line may say and the listener may never hear.
_INTERNAL_NAMES = (
    "musicbrainz", "deezer", "discogs", "lastfm", "last.fm", "itunes", "youtube",
    "proposer", "catalog", "ranker", "verifier", "constraint", "funnel",
    "pipeline", "llm",
)


def _shortage_log(caplog):
    """Capture the shortage module's own diagnosis lines."""
    return caplog.at_level(logging.WARNING, logger="app.services.shortage_causes")


def _diagnosis(caplog) -> str:
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == "app.services.shortage_causes"
    )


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
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=set(),
            profile_grounded_only=False,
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
            unique: int | None = None, provider_parse_error: int = 0,
            mixed_failure: int = 0) -> dict[str, int]:
    """`verified` is `strict_resolved` — per PROPOSAL, drops included.
    `unique` is what the verifier actually delivered after its own drops and
    its cross-script dedup; it defaults to the no-duplicate case so only the
    tests that care about duplicate proposals have to state it."""
    verified = ranked if verified is None else verified
    unique = verified - no_preview - invalid_id if unique is None else unique
    post_seen = unique if post_seen is None else post_seen
    funnel = {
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
    if provider_parse_error:
        funnel["provider_parse_error"] = provider_parse_error
    if mixed_failure:
        funnel["mixed_failure"] = mixed_failure
    return funnel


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
                          shortage=None, record=None, language="en"):
            self.respond_calls.append({
                "pool": list(pool),
                "k_deliver": k_deliver,
                "focus_artist": focus_artist,
                # The builder's decision, not the raw flag, so handing the
                # responder `flags.wants_novelty` again is visible here.
                "novelty": novelty,
                # The listener taste, in display names.
                "profile": profile,
                "shortage": shortage,
            })
            if isinstance(self.payload, Exception):
                raise self.payload
            return self.payload

        async def respond_no_candidates(
            user_message, facts, *, technical_failure=False, record=None, language="en"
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


async def _run(constraints, pool, funnel, limit=5, language="en"):
    # The gated batch is the pool itself here, since these cases are about the
    # bands rather than the pool being a slice of a wider batch.
    return await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), constraints, pool, limit,
        gate_batch=pool, record=RequestRecord(funnel=funnel), language=language,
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
    assert str(Cause.NOTHING_FOUND) in facts


async def test_ranked_zero_responder_failure_uses_english_fallback(monkeypatch):
    _FakeResponder(monkeypatch, ResponderFailure("provider_error"))
    result = await _run(_constraints(), [], _funnel(0, proposed=30, verified=0))
    assert result.picks == []
    assert result.counts == {"delivered": 0, "responder_fallback": 1}
    # Constraints/causes named, refinement asked — deterministic English.
    assert "could not find any tracks" in result.summary
    assert str(Cause.NOTHING_FOUND) in result.summary
    assert result.summary.endswith("Could you broaden or adjust the request?")


async def test_the_portuguese_fallback_summary_splices_no_english(monkeypatch):
    """The facts are English on the way into the responder; when that call
    fails they are read by the listener instead."""
    _FakeResponder(monkeypatch, ResponderFailure("provider_error"))
    constraints = _constraints(
        seed_artists=[_unresolved("Ghost Band", lookup_failed=False)]
    )
    constraints.ranker.target_genres = ["jazz"]
    result = await _run(
        constraints, [], _funnel(0, proposed=30, verified=0), language="pt-BR"
    )
    assert result.summary.startswith("Não encontramos nenhuma faixa")
    for english in ("Requested genres", str(Cause.NOTHING_FOUND),
                    "could not be found in our data", "your request"):
        assert english not in result.summary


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


async def test_no_shortage_when_ranked_covers_a_smaller_route_limit(monkeypatch, flag_off):
    # limit=3 → k_deliver=3: a pool of 4 fills the request, so claiming a
    # shortage of 4 against a target of 3 would be a false statement.
    fake = _FakeResponder(monkeypatch, {"message": "here are three", "picks": []})
    result = await _run(_constraints(), _pool(4), _funnel(4), limit=3)
    assert fake.respond_calls[0]["shortage"] is None
    assert fake.respond_calls[0]["k_deliver"] == 3
    assert result.counts["delivered"] == 3


# --- band 5-11: top-up lane flag ----------------------------------------------


@pytest.mark.parametrize(
    "ranked,expect_topup_skip",
    [
        # ranked == k_deliver: the shortage predicate is strict, so five is
        # the top-up band's floor, not a shortage.
        pytest.param(5, True, id="starts_at_ranked_five"),
        pytest.param(12, False, id="normal_band_has_no_topup_or_shortage"),
    ],
)
async def test_topup_band_flag_off(monkeypatch, flag_off, ranked, expect_topup_skip):
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    result = await _run(_constraints(), _pool(ranked), _funnel(ranked))
    if expect_topup_skip:
        assert result.counts["topup_skipped_disabled"] == 1
    else:
        assert "topup_skipped_disabled" not in result.counts
    assert fake.respond_calls[0]["shortage"] is None  # not a shortage band
    assert result.counts["delivered"] == 5  # normal delivery target


async def test_the_listener_profile_reaches_the_responder(monkeypatch):
    """The builder's display-name copy travels to the reply writer, which only
    this seam can show."""
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    constraints = _constraints()
    constraints.responder = ResponderDirectives(
        profile_genres=["j-rock"], profile_core_artists=["Ave Mujica"]
    )

    await _run(constraints, _pool(12), _funnel(12))

    assert fake.respond_calls[0]["profile"] is constraints.responder


# --- degradation ---------------------------------------------------------------


async def test_responder_failure_backfills_with_english_fallback(monkeypatch):
    _FakeResponder(monkeypatch, ResponderFailure("unparseable_output"))
    result = await _run(_constraints(), _pool(3), _funnel(3))
    assert result.counts["responder_fallback"] == 1
    assert result.counts["delivered"] == 3
    # Picks come from ranking order with template justifications.
    assert [p.candidate.artist for p in result.picks] == ["Artist 1", "Artist 2", "Artist 3"]
    assert all(p.justification for p in result.picks)
    # English fallback message plus the shortage sentence.
    assert "We found 3 verified track(s)" in result.summary
    assert "Only 3 track(s) matched your request" in result.summary


# --- more_by dead-ends ---------------------------------------------------------


def test_no_shortage_sentence_names_an_internal_system():
    """The specifics live in the log line, so no listener-facing sentence names
    part of the system; each is reached through a cause builder so the rendered
    fact lists are what is checked."""
    focus = ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk")
    reached = {
        Cause.NOT_SEARCHED: shortage_causes.pipeline_cause(
            _constraints(), recommendation_service._proposer_failure_counts()
        ),
        Cause.PARTLY_SEARCHED: shortage_causes.pipeline_cause(
            _constraints(), _funnel(0, proposed=8, verified=0, search_error=3)
        ),
        Cause.NOTHING_FOUND: shortage_causes.focus_cause(
            focus, _funnel(0, proposed=30, verified=0)
        ),
        Cause.ALL_REMOVED: shortage_causes.pipeline_cause(
            _constraints(), _funnel(0, proposed=10, verified=4, post_seen=0)
        ),
    }
    assert reached == {cause: cause for cause in Cause}
    assert len({str(cause) for cause in Cause}) == 4
    sentences = []
    for language in LANGUAGES:
        sentences += [cause.sentence(language) for cause in Cause]
        sentences += shortage_causes.no_candidate_facts(
            _constraints(focus=focus),
            _funnel(0, proposed=30, verified=0, search_error=30),
            language,
        )
        sentences += shortage_causes.no_candidate_facts(
            _constraints(seed_artists=[_unresolved("Björk", lookup_failed=True)]),
            _funnel(0, proposed=0, verified=0),
            language,
        )
    for sentence in sentences:
        leaked = [name for name in _INTERNAL_NAMES if name in sentence.lower()]
        assert not leaked, (sentence, leaked)


# --- technical failures are never dressed up as the listener's fault ------------
#
# Two ways the pipeline comes back empty through no fault of the request: the
# proposer never answered, and every catalog lookup errored.


@pytest.mark.parametrize(
    "funnel_kwargs,expected_cause,expected_technical",
    [
        pytest.param(
            dict(proposed=8, verified=0, search_error=8),
            Cause.NOT_SEARCHED, None, id="total_catalog_outage",
        ),
        pytest.param(
            # 3 of 8 lookups errored and the rest found nothing, which must
            # not collapse into a healthy-empty explanation.
            dict(proposed=8, verified=0, search_error=3),
            Cause.PARTLY_SEARCHED, None, id="partial_catalog_outage_is_mixed",
        ),
        pytest.param(
            dict(proposed=10, verified=4, post_seen=0, no_preview=3, invalid_id=1),
            Cause.ALL_REMOVED, None, id="verifier_drop_wins_over_seen_filter",
        ),
        pytest.param(
            dict(proposed=0, verified=0),
            Cause.NOTHING_FOUND, None, id="zero_proposals_never_claims_verification_ran",
        ),
        pytest.param(
            dict(proposed=0, verified=0, extra={"proposer_raw": 3, "proposer_malformed": 3}),
            Cause.NOT_SEARCHED, True,
            id="malformed_only_cleaning_is_a_technical_failure_not_a_removal",
        ),
        pytest.param(
            dict(
                proposed=0, verified=0,
                extra={"proposer_raw": 5, "proposer_blocklisted": 5},
            ),
            Cause.ALL_REMOVED, False,
            id="blocklisted_cleaning_stays_a_removal_without_malformed",
        ),
    ],
)
def test_pipeline_cause_table(funnel_kwargs, expected_cause, expected_technical):
    extra = funnel_kwargs.pop("extra", None)
    funnel = _funnel(0, **funnel_kwargs)
    if extra:
        funnel.update(extra)
    assert shortage_causes.pipeline_cause(_constraints(), funnel) is expected_cause
    if expected_technical is not None:
        assert shortage_causes.technical_failure(_constraints(), funnel) is expected_technical


def test_proposer_failure_counts_pipeline_cause_is_not_searched(caplog):
    """The proposer's own not-searched funnel shape, distinct from every row
    above since it never reaches the catalog at all."""
    funnel = recommendation_service._proposer_failure_counts()
    with _shortage_log(caplog):
        cause = shortage_causes.pipeline_cause(_constraints(), funnel)
    assert cause is Cause.NOT_SEARCHED  # never the model's own empty answer
    assert "proposer failed" in _diagnosis(caplog)


async def test_no_candidates_technical_mode_tracks_the_catalog_outage(monkeypatch):
    search_error, expected_technical = 8, True
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    result = await _run(
        _constraints(), [], _funnel(0, proposed=8, verified=0, search_error=search_error)
    )
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is expected_technical
    if expected_technical:
        assert str(Cause.NOT_SEARCHED) in call["facts"]
        assert result.summary == "deu ruim aqui"


async def test_technical_failure_fallback_asks_for_a_retry_not_a_broader_request(monkeypatch):
    _FakeResponder(monkeypatch, ResponderFailure("provider_error"))
    result = await _run(
        _constraints(), [], _funnel(0, proposed=8, verified=0, search_error=8)
    )
    assert result.counts == {"delivered": 0, "responder_fallback": 1}
    assert "technical problem" in result.summary
    assert result.summary.endswith("Please try the same request again in a moment.")
    assert "broaden" not in result.summary


async def test_proposer_failure_reports_its_funnel_counter_and_marks_the_record(
    db, monkeypatch
):
    fake = _FakeResponder(monkeypatch, {"message": "problema técnico", "picks": []})

    async def propose(_plan, _constraints, record=None):
        raise ProposerFailure("provider_error")

    async def verify(
        _proposals, _providers, *, per_name_limit, record=None, storefront_country=None,
        preferred=None,
    ):
        raise AssertionError("verification must not run without proposals")

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    await ensure_user(db, "proposer-down")
    profile = UserProfile(user_id="proposer-down", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    record = RequestRecord()
    result = await recommendation_service.generate_recommendations(
        "recommend something", 5, profile.id, db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(), constraints=_constraints(), record=record,
    )

    assert result["items"] == []
    assert result["summary"] == "problema técnico"
    counts = result["verification_counts"]
    assert counts["proposer_failed"] == 1
    assert (counts["proposed"], counts["ranked"], counts["delivered"]) == (0, 0, 0)
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    assert str(Cause.NOTHING_FOUND) not in call["facts"]
    assert str(Cause.NOT_SEARCHED) in call["facts"]
    # Zero tracks because our proposer was gone: the row is an error one
    # tagged with the stage that broke, degraded, and the listener still gets
    # the reply. A run counting outages must not read this as a request
    # nothing matched.
    assert (record.outcome, record.degraded) == ("error", True)
    assert record.error == "proposer_failed"
    assert record.funnel["delivered"] == 0


# --- verifier drops are never folded into the seen filter's cause ---------------
#
# `strict_resolved` counts matches before the verifier discards the unplayable
# ones, so an all-dropped batch must not read as "already heard". Both are
# removals to the listener and the log tells them apart, quoting only proposal
# units: suggested tracks and the verifier's own drop tallies.


def _unresolved(query: str, *, lookup_failed: bool) -> ResolvedArtist:
    return ResolvedArtist(query=query, resolved=False, lookup_failed=lookup_failed)


@pytest.mark.parametrize(
    "focus,funnel_kwargs,expected_cause,expected_technical",
    [
        pytest.param(
            ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk"),
            dict(proposed=30, verified=12, post_seen=0),
            Cause.ALL_REMOVED, None,
            id="blocklist_emptied_discography",
        ),
        pytest.param(
            ResolvedArtist(query="Björk", resolved=True, canonical_name="Björk"),
            dict(proposed=30, verified=0, search_error=30),
            Cause.NOT_SEARCHED, None,
            id="focus_total_catalog_outage",
        ),
        pytest.param(
            _unresolved("Björk", lookup_failed=True),
            dict(proposed=0, verified=0),
            Cause.NOT_SEARCHED, None,
            id="focus_mb_outage_replaces_the_artist_not_found_cause",
        ),
        pytest.param(
            _unresolved("Ghost Band", lookup_failed=False),
            dict(proposed=0, verified=0),
            Cause.NOTHING_FOUND, None,
            id="focus_genuinely_unknown_artist_keeps_the_not_found_cause",
        ),
        pytest.param(
            # Resolved by the tag rescue, so there is no MB row to list a
            # discography from: nothing failed and nothing was searched.
            ResolvedArtist(query="Sobs", resolved=True, canonical_name="Sobs", mb_absent=True),
            dict(proposed=0, verified=0),
            Cause.NOT_SEARCHED, False,
            id="focus_grounded_outside_mb_gets_its_own_cause",
        ),
    ],
)
def test_focus_cause_table(focus, funnel_kwargs, expected_cause, expected_technical):
    funnel = _funnel(0, **funnel_kwargs)
    assert shortage_causes.focus_cause(focus, funnel) is expected_cause
    if expected_technical is not None:
        assert shortage_causes.technical_failure(_constraints(focus=focus), funnel) is (
            expected_technical
        )


async def test_verifier_drop_cause_is_not_a_technical_failure(monkeypatch):
    # Undeliverable matches are an honest dead end rather than an outage, so the
    # listener may still be asked to refine.
    fake = _FakeResponder(monkeypatch, {"message": "nada tocável", "picks": []})
    await _run(
        _constraints(),
        [],
        _funnel(0, proposed=10, verified=4, post_seen=0, no_preview=4),
    )
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is False
    assert str(Cause.ALL_REMOVED) in call["facts"]


# --- an MB outage is our failure, never an unknown artist -----------------------


@pytest.mark.parametrize(
    "make_constraints,degraded,funnel_kwargs,expected_technical,contains,excludes",
    [
        pytest.param(
            lambda: _constraints(focus=_unresolved("Björk", lookup_failed=True)),
            ["mb_unavailable", "seed_unresolved:Björk"],
            dict(proposed=0, verified=0),
            True,
            (str(Cause.NOT_SEARCHED),),
            (str(Cause.NOTHING_FOUND),),
            id="focus_mb_outage_is_technical",
        ),
        pytest.param(
            lambda: _constraints(seed_artists=[_unresolved("Björk", lookup_failed=True)]),
            ["mb_unavailable", "seed_unresolved:Björk"],
            dict(proposed=30, verified=0),
            True,
            (str(Cause.NOT_SEARCHED), '"Björk" was never looked up'),
            ("could not be found in our data",),
            id="seed_mb_outage_is_technical",
        ),
        pytest.param(
            lambda: _constraints(
                seed_artists=[_unresolved("Ghost Band", lookup_failed=False)]
            ),
            ["seed_unresolved:Ghost Band"],
            dict(proposed=30, verified=0),
            False,
            ('"Ghost Band" could not be found in our data',),
            (),
            id="genuinely_unknown_seed_stays_normal",
        ),
    ],
)
async def test_no_candidates_mode_reflects_reference_lookup_outcome(
    monkeypatch, make_constraints, degraded, funnel_kwargs, expected_technical,
    contains, excludes,
):
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    constraints = make_constraints()
    constraints.degraded = degraded
    await _run(constraints, [], _funnel(0, **funnel_kwargs))
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is expected_technical
    for fragment in contains:
        assert any(fragment in fact for fact in call["facts"])
    for fragment in excludes:
        assert not any(fragment in fact for fact in call["facts"])


def test_a_failed_song_lookup_gives_the_artist_and_song_separate_causes():
    """The song "Björk" was never looked up while the artist of that name was
    and is absent, so matching by bare display name would give both one cause."""
    constraints = _constraints(
        seed_artists=[_unresolved("Björk", lookup_failed=False)],
        seed_songs=[
            ResolvedSong(
                query_artist=None, query_title="Björk", resolved=False,
                lookup_failed=True,
            )
        ],
    )
    facts = shortage_causes.no_candidate_facts(
        constraints, _funnel(0, proposed=30, verified=0)
    )
    assert facts[-2:] == [
        'The artist reference "Björk" could not be found in our data.',
        'The song reference "Björk" was never looked up: the query failed with a '
        "technical error, so nothing is known about it either way.",
    ]
    assert shortage_causes.failed_lookup_count(constraints) == 1


def test_a_resolved_seed_keeps_a_failed_lookup_out_of_the_technical_mode():
    # Still grounded and genuinely searched, so the refinement question stands
    # and only the failed reference's own fact line changes.
    constraints = _constraints(seed_artists=[
        ResolvedArtist(query="Portishead", resolved=True, canonical_name="Portishead"),
        _unresolved("Björk", lookup_failed=True),
    ])
    assert shortage_causes.technical_failure(
        constraints, _funnel(0, proposed=30, verified=0)
    ) is False


async def test_discography_outage_is_not_an_artist_without_recordings(db, monkeypatch):
    """The artist canonicalized fine and then the discography query never ran,
    so an empty proposal list must not read as "no recordings by this
    artist"."""
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    focus = ResolvedArtist(
        query="Björk", resolved=True, canonical_name="Björk", artist_id=1
    )

    async def unavailable(_focus, _profile_id, _limit, *, blocklist, degraded):
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")

    async def verify(
        _proposals, _providers, *, per_name_limit, record=None, storefront_country=None,
        preferred=None,
    ):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", unavailable)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    constraints = _constraints(focus=focus)
    await ensure_user(db, "discography-down")
    profile = UserProfile(user_id="discography-down", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        "more by Björk", 5, profile.id, db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(), constraints=constraints,
    )

    assert focus.lookup_failed is True
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    (fact,) = call["facts"]
    assert fact == str(Cause.NOT_SEARCHED)
    counts = result["verification_counts"]
    assert counts["seed_lookup_failed"] == 1
    assert counts["degraded_mb_unavailable"] == 1


# --- a model that proposed nothing is a dead end, not a verification failure -----


async def test_cleaned_to_zero_reaches_the_responder_as_its_own_cause(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "tudo já tocado", "picks": []})

    async def propose(_plan, _constraints, record=None):
        return ProposalBatch(tracks=[], raw_count=4, blocklisted=4, malformed=0)

    async def verify(
        _proposals, _providers, *, per_name_limit, record=None, storefront_country=None,
        preferred=None,
    ):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    await ensure_user(db, "cleaned-to-zero")
    profile = UserProfile(user_id="cleaned-to-zero", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        "recommend something", 5, profile.id, db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(), constraints=_constraints(),
    )

    counts = result["verification_counts"]
    assert (counts["proposed"], counts["proposer_raw"], counts["proposer_blocklisted"]) == (0, 4, 4)
    assert "proposer_malformed" not in counts  # omit-when-zero
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is False  # an honest dead end, not an outage
    assert str(Cause.ALL_REMOVED) in call["facts"]
    assert str(Cause.NOTHING_FOUND) not in call["facts"]


async def test_a_served_fallback_grounds_a_focus_mb_could_not(db, monkeypatch):
    """The reference arrives unresolved, but a catalog just listed the artist's
    tracks, so the not-found line behind that listing would be false."""
    fake = _FakeResponder(monkeypatch, {"message": "ok", "picks": []})
    focus = ResolvedArtist(query="Sobs", resolved=False, mb_absent=True)

    async def sample(_focus, _profile_id, _limit, *, blocklist, degraded):
        return ProposalBatch(
            tracks=[], raw_count=40, blocklisted=40, malformed=0,
            fallback_source="lastfm",
        )

    async def verify(
        _proposals, _providers, *, per_name_limit, record=None, storefront_country=None,
        preferred=None,
    ):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", sample)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    await ensure_user(db, "fallback-grounded")
    profile = UserProfile(user_id="fallback-grounded", profile_text="likes indie")
    db.add(profile)
    await db.flush()
    await recommendation_service.generate_recommendations(
        "more by Sobs", 5, profile.id, db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(), constraints=_constraints(focus=focus),
    )

    assert focus.resolved is True
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is False
    (fact,) = call["facts"]
    assert fact == str(Cause.ALL_REMOVED)


async def test_an_unreachable_fallback_is_not_an_unknown_artist(db, monkeypatch):
    """Nothing was listed because nothing answered, so blaming the reference
    would state a search that never ran."""
    fake = _FakeResponder(monkeypatch, {"message": "deu ruim aqui", "picks": []})
    focus = ResolvedArtist(query="Sobs", resolved=False, mb_absent=True)

    async def sample(_focus, _profile_id, _limit, *, blocklist, degraded):
        degraded.append("lastfm_unavailable")
        return ProposalBatch(
            tracks=[], raw_count=0, blocklisted=0, malformed=0,
            fallback_unavailable=True,
        )

    async def verify(
        _proposals, _providers, *, per_name_limit, record=None, storefront_country=None,
        preferred=None,
    ):
        return VerificationBatch(candidates=[], counts=VerificationCounts())

    monkeypatch.setattr(recommendation_service, "more_by_artist_proposals", sample)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)

    await ensure_user(db, "fallback-down")
    profile = UserProfile(user_id="fallback-down", profile_text="likes indie")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        "more by Sobs", 5, profile.id, db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(), constraints=_constraints(focus=focus),
    )

    assert focus.resolved is False  # nothing listed it, so nothing grounded it
    call = fake.no_candidates_calls[0]
    assert call["technical_failure"] is True
    (fact,) = call["facts"]
    assert fact == str(Cause.NOT_SEARCHED)
    counts = result["verification_counts"]
    assert counts["discography_unavailable"] == 1
    assert counts["degraded_lastfm_unavailable"] == 1
    # The prefix that means "a listing was served" must not pick this up.
    assert "focus_not_indexed" in counts


# --- validation rejected everything: a zero delivery is never silent ------------
#
# `repair_picks` can empty a non-empty ranked pool: the focus identity test has
# no gate counterpart, so a pool of other artists' tracks survives ranking and
# dies here.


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

    # Every ranked track is by someone else, so the focus invariant drops the
    # responder's pick and the backfill has nothing left to offer.
    result = await recommendation_service._respond_v2(
        "more by Björk", PlanDecision(), _constraints(focus=focus), pool, 5,
        gate_batch=pool, record=RequestRecord(funnel=funnel), language="en",
    )

    assert result.picks == []
    assert result.counts["delivered"] == 0
    assert funnel["validation_dropped_all"] == 1
    # The recommend-mode call was answered, and the turn still explained itself
    # instead of shipping that message with no picks.
    assert fake.respond_calls
    assert len(fake.no_candidates_calls) == 1
    (fact,) = fake.no_candidates_calls[0]["facts"]
    assert fact == str(Cause.ALL_REMOVED)
    assert fake.no_candidates_calls[0]["technical_failure"] is False


# --- delivery warns ------------------------------------------------------------


@pytest.mark.parametrize(
    "picks,expect_warning,expected_overlap",
    [
        pytest.param(
            [
                RepairedPick(candidate=_candidate("A", "1", ["rock"]), justification="j"),
                RepairedPick(candidate=_candidate("B", "2", ["hard rock"]), justification="j"),
                RepairedPick(candidate=_candidate("C", "3", ["jazz"]), justification="j"),
            ],
            True, (2, 3), id="fires_over_half",
        ),
        pytest.param(
            [
                RepairedPick(candidate=_candidate("A", "1", ["rock"]), justification="j"),
                RepairedPick(candidate=_candidate("B", "2", ["jazz"]), justification="j"),
            ],
            False, (1, 2), id="quiet_at_half_or_below",
        ),
    ],
)
def test_novelty_overlap_warning(caplog, picks, expect_warning, expected_overlap):
    constraints = _constraints()
    constraints.ranker.novelty = True
    constraints.ranker_context.profile_genres = ["rock"]
    record = RequestRecord()
    with caplog.at_level(logging.WARNING, logger="app.services.recommendation_service"):
        counts = recommendation_service._warning_counts(picks, constraints, record)
    if expect_warning:
        assert counts["novelty_overlap_warning"] == 1
        assert "novelty overlap" in caplog.text
    else:
        assert counts == {}
    # Measured on every novelty turn, warn or not: the record keeps the raw
    # pair the 0/1 flag above discards.
    assert (
        record.profile_genre_overlap.overlapping,
        record.profile_genre_overlap.delivered,
    ) == expected_overlap


def test_unverified_claim_warning_counts_gate_term_claims_but_not_substrings(caplog):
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
        # "vibrant" contains "br" but not as a word, so it must not count.
        RepairedPick(candidate=honest_pick, justification="A vibrant track you might enjoy."),
    ]
    with caplog.at_level(logging.WARNING, logger="app.services.recommendation_service"):
        counts = recommendation_service._warning_counts(
            picks, constraints, RequestRecord()
        )
    assert counts["unverified_claim_warning"] == 2
    assert "claim an exclusive-gate term" in caplog.text

    # "popular" contains "pop" but not as a word, so a substring gate term
    # must not count either, against an unrelated gate set.
    substring_constraints = _constraints()
    substring_constraints.gates.genre_gate = ["pop", "rap"]
    substring_pick = _candidate("D", "4")
    substring_pick.roles = [UNVERIFIED_GENRE]
    assert recommendation_service._warning_counts(
        [
            RepairedPick(
                candidate=substring_pick,
                justification="A popular track wrapped in warm production.",
            )
        ],
        substring_constraints,
        RequestRecord(),
    ) == {}


async def test_post_rank_zero_path_routes_into_no_candidates(db, monkeypatch):
    fake = _FakeResponder(monkeypatch, {"message": "filters ate it all", "picks": []})

    async def propose(_plan, _constraints, record=None):
        return _proposal_batch(ProposedTrack(artist="Radiohead", title="Idioteque"))

    async def verify(
        _proposals, _providers, *, per_name_limit, record=None, storefront_country=None,
        preferred=None,
    ):
        return VerificationBatch(
            candidates=[_candidate("Radiohead", "Idioteque")],
            counts=VerificationCounts(strict_resolved=1),
        )

    async def enrich(_candidates, _db, _record=None):
        return None

    def gates(
        candidates, _gates, _directives, _context, *, record: RequestRecord | None = None
    ):
        return [], {"exclude_genres": len(candidates)}

    monkeypatch.setattr(recommendation_service, "propose_tracks", propose)
    monkeypatch.setattr(recommendation_service, "verify_proposals", verify)
    monkeypatch.setattr(recommendation_service, "enrich_candidates", enrich)
    monkeypatch.setattr(recommendation_service, "apply_gates", gates)

    await ensure_user(db, "zero-post-rank")
    profile = UserProfile(user_id="zero-post-rank", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    result = await recommendation_service.generate_recommendations(
        "recommend something", 5, profile.id, db,
        await conversation_service.create_or_reuse_draft(db, profile.id),
        plan=PlanDecision(), constraints=_constraints(),
    )

    assert result["summary"] == "filters ate it all"
    counts = result["verification_counts"]
    assert counts["post_seen_filter"] == 1
    assert (counts["post_gates"], counts["ranked"], counts["delivered"]) == (0, 0, 0)
    facts = fake.no_candidates_calls[0]["facts"]
    assert str(Cause.ALL_REMOVED) in facts
