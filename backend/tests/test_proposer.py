"""§7 proposer: response envelope parsing, blocklist filtering, retry policy.

The response schema wraps the track array in a top-level object ({"tracks":
[...]}) rather than a bare top-level array, because some OpenAI-compatible
providers (Groq) reject a top-level array under strict json_schema mode;
Gemini accepts both. _parse_tracks must handle the object envelope.
"""
import asyncio
import logging

import pytest

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.text_normalize import normalize_dedup_key, track_key
from app.config import get_settings
from app.llm.base import LLMResponse
from app.llm.fallback_telemetry import fallback_counts
from app.services import proposer
from app.services.constraints.model import (
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
)
from app.services.planner import PlanDecision
from app.services.proposer import (
    ProposedTrack,
    ProposerFailure,
    _clean_tracks,
    _parse_tracks,
)


def _constraints(desired_count: int = 30, blocklist: set | None = None) -> ConstraintSet:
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
            active_blocklist=blocklist or set(),
            profile_grounded_only=False,
            novelty_instruction=False,
            fresh_instruction=False,
            desired_count=desired_count,
        ),
    )


def test_parse_tracks_unwraps_the_object_envelope():
    content = '{"tracks":[{"artist":"Miles Davis","title":"So What"}]}'
    assert _parse_tracks(content) == [{"artist": "Miles Davis", "title": "So What"}]


def test_parse_tracks_tolerates_a_bare_array():
    content = '[{"artist":"Miles Davis","title":"So What"}]'
    assert _parse_tracks(content) == [{"artist": "Miles Davis", "title": "So What"}]


def test_parse_tracks_strips_markdown_fences():
    content = '```json\n{"tracks":[{"artist":"A","title":"B"}]}\n```'
    assert _parse_tracks(content) == [{"artist": "A", "title": "B"}]


def test_parse_tracks_rejects_missing_tracks_key():
    assert _parse_tracks('{"other":[]}') is None


def test_parse_tracks_rejects_invalid_json():
    assert _parse_tracks("not json") is None


def test_parse_tracks_rejects_non_string_content():
    assert _parse_tracks(None) is None


def test_clean_tracks_drops_blocklisted_and_malformed_entries():
    constraints = _constraints(blocklist={("artist a", "song a")})
    raw = [
        {"artist": "Artist A", "title": "Song A"},  # blocklisted
        {"artist": "Artist B", "title": "Song B"},
        {"artist": "", "title": "Song C"},  # empty artist
        {"artist": "Artist D"},  # missing title
        "not a dict",
        {"artist": "Artist E", "title": "Song E"},
    ]
    batch = _clean_tracks(raw, constraints)
    assert batch.tracks == [
        ProposedTrack(artist="Artist B", title="Song B"),
        ProposedTrack(artist="Artist E", title="Song E"),
    ]
    # The drop reasons are counted apart: downstream has to be able to say WHY
    # a proposal list came back empty (§12), not just that it did.
    assert (batch.raw_count, batch.blocklisted, batch.malformed) == (6, 1, 3)


def test_clean_tracks_drops_a_blocklisted_track_named_in_the_other_script():
    """The blocklist row was persisted under the catalog's romanized credit;
    the proposer named the same track natively. §7's unconditional no-repeat
    has to hold across the two spellings."""
    constraints = _constraints(blocklist={("tokyo tefutefu", "misery")})
    raw = [
        {"artist": "TOKYOてふてふ", "title": "Misery"},
        {"artist": "TOKYOてふてふ", "title": "Another Song"},
    ]
    batch = _clean_tracks(raw, constraints)
    assert batch.tracks == [ProposedTrack(artist="TOKYOてふてふ", title="Another Song")]
    assert batch.blocklisted == 1


# Three artist spellings on one romanization, forced through the `_alias` seam
# for the reason given in tests/test_alias_index.py: which strings collide is
# pykakasi/pypinyin dictionary data, not behaviour of ours. Titles keep their
# own alias, so a pair is contested only when both halves are.
_COLLIDING_ARTISTS = {
    normalize_dedup_key(name): "natsume" for name in ("Natsume", "夏目", "奈津目")
}


class _CollidingTrackIndex(TrackAliasIndex):
    _alias = staticmethod(
        lambda key: (_COLLIDING_ARTISTS.get(key[0], key[0]), key[1])
    )


@pytest.fixture
def colliding_romanization(monkeypatch):
    monkeypatch.setattr(proposer, "TrackAliasIndex", _CollidingTrackIndex)


def test_one_blocklist_row_does_not_drop_two_proposals_that_read_alike(
    colliding_romanization,
):
    """The blocklist holds one key per romanization however many proposals
    arrive, so a proposal-blind index gave each native a one-member bucket and
    dropped both — a track the listener has never seen, erased."""
    constraints = _constraints(blocklist={track_key("Natsume", "Misery")})
    raw = [
        {"artist": "Natsume", "title": "Misery"},
        {"artist": "夏目", "title": "Misery"},
        {"artist": "奈津目", "title": "Misery"},
    ]
    batch = _clean_tracks(raw, constraints)
    # Only the exact spelling: exact keys stay authoritative under ambiguity.
    assert batch.tracks == [
        ProposedTrack(artist="夏目", title="Misery"),
        ProposedTrack(artist="奈津目", title="Misery"),
    ]
    assert batch.blocklisted == 1


def test_a_blocklist_row_still_drops_the_one_proposal_it_names(
    colliding_romanization,
):
    constraints = _constraints(blocklist={track_key("Natsume", "Misery")})
    raw = [
        {"artist": "夏目", "title": "Misery"},
        {"artist": "夏目", "title": "Another Song"},
    ]
    batch = _clean_tracks(raw, constraints)
    assert batch.tracks == [ProposedTrack(artist="夏目", title="Another Song")]
    assert batch.blocklisted == 1


def test_clean_tracks_caps_at_desired_count():
    constraints = _constraints(desired_count=2)
    raw = [{"artist": f"Artist {i}", "title": f"Song {i}"} for i in range(5)]
    batch = _clean_tracks(raw, constraints)
    assert len(batch.tracks) == 2
    # Entries past the cap were never wanted, so they are not losses.
    assert (batch.blocklisted, batch.malformed) == (0, 0)


def test_clean_tracks_zero_desired_count_yields_nothing():
    constraints = _constraints(desired_count=0)
    raw = [{"artist": "A", "title": "B"}]
    assert _clean_tracks(raw, constraints).tracks == []


def test_a_fully_blocklisted_list_is_reported_as_dropped_not_as_silence():
    """The model DID suggest tracks; the listener's own history removed them
    all. The counts are what lets the reply say so instead of claiming the
    model produced nothing."""
    constraints = _constraints(blocklist={("artist a", "song a"), ("artist b", "song b")})
    raw = [
        {"artist": "Artist A", "title": "Song A"},
        {"artist": "Artist B", "title": "Song B"},
    ]
    batch = _clean_tracks(raw, constraints)
    assert batch.tracks == []
    assert (batch.raw_count, batch.blocklisted, batch.malformed) == (2, 2, 0)


# --- retry backoff -----------------------------------------------------------

class _RateLimitError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.status_code = 429


class _FakeLLM:
    """Scripted provider: each outcome is an exception to raise or a content
    string to return."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)
        self.calls = 0

    async def generate(self, messages, temperature, max_tokens, *, response_format=None):
        self.calls += 1
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResponse(content=outcome)


async def test_propose_tracks_logs_parsed_tracks_at_debug(monkeypatch, caplog):
    fake = _FakeLLM(['{"tracks":[{"artist":"A","title":"B"}]}'])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    constraints = _constraints()
    with caplog.at_level(logging.DEBUG, logger="app.services.proposer"):
        batch = await proposer.propose_tracks(PlanDecision(), constraints)
    assert batch.tracks == [ProposedTrack(artist="A", title="B")]
    assert "[proposer] parsed tracks:" in caplog.text


async def test_retry_sleep_reflects_the_parsed_rate_limit_message(monkeypatch):
    """The sleep duration must come from retry_delay_seconds parsing the
    provider's message, not the flat _RETRY_BACKOFF_SECONDS default."""
    fake = _FakeLLM([
        _RateLimitError("Rate limit reached. Please try again in 2.5s."),
        '{"tracks":[{"artist":"A","title":"B"}]}',
    ])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    constraints = _constraints()
    batch = await proposer.propose_tracks(PlanDecision(), constraints)
    assert fake.calls == 2
    assert sleeps == [2.5]
    assert batch.tracks == [ProposedTrack(artist="A", title="B")]


async def test_retry_sleep_is_truncated_to_the_stage_bound(monkeypatch):
    """A wait longer than the proposer's share of the §14 wall budget is served
    truncated — the retry still happens, just sooner than the provider asked."""
    settings = get_settings()
    requested = (
        settings.PROPOSER_RETRY_MAX_DELAY_SECONDS
        + settings.PROPOSER_RETRY_SKIP_ABOVE_SECONDS
    ) / 2
    fake = _FakeLLM([
        _RateLimitError(f"Rate limit reached. Please try again in {requested}s."),
        '{"tracks":[{"artist":"A","title":"B"}]}',
    ])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    batch = await proposer.propose_tracks(PlanDecision(), _constraints())
    assert fake.calls == 2
    assert sleeps == [settings.PROPOSER_RETRY_MAX_DELAY_SECONDS]
    assert batch.tracks == [ProposedTrack(artist="A", title="B")]


async def test_backoff_past_the_skip_threshold_fails_without_sleeping(
    monkeypatch, fallback_llm
):
    """Far past the bound, the truncated retry would only draw a second 429:
    raise the typed failure now and leave the wall budget to the fallback."""
    requested = get_settings().PROPOSER_RETRY_SKIP_ABOVE_SECONDS + 1
    fake = _FakeLLM([
        _RateLimitError(f"Rate limit reached. Please try again in {requested}s."),
    ])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    # This is an outage, so the call reaches the fallback lookup: pin it to
    # "none configured" instead of whatever the ambient .env happens to hold.
    fallback_llm(None)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())
    assert fake.calls == 1
    assert sleeps == []


# --- typed failure (§14) -----------------------------------------------------
#
# A dead proposer must never look like an empty proposal: the pipeline reads
# `proposed == 0` as a shortage the listener caused, so the failure has to
# arrive as its own exception.


async def test_exhausted_provider_raises_proposer_failure(monkeypatch, fallback_llm):
    fake = _FakeLLM([
        _RateLimitError("Rate limit reached."),
        _RateLimitError("Rate limit reached."),
    ])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    # Both attempts are outages, so the fallback lookup runs: pin it to "none
    # configured" instead of whatever the ambient .env happens to hold.
    fallback_llm(None)

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())
    assert fake.calls == 2


async def test_non_retryable_provider_error_raises_without_a_second_attempt(monkeypatch):
    fake = _FakeLLM([ValueError("bad request")])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())
    assert fake.calls == 1


async def test_unparseable_output_raises_proposer_failure(monkeypatch):
    fake = _FakeLLM(["not json at all"])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())


async def test_a_valid_empty_proposal_is_not_a_failure(monkeypatch):
    """The model answered, it just proposed nothing that survived cleaning —
    a legitimate empty result, not the technical failure above."""
    fake = _FakeLLM(['{"tracks":[]}'])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    batch = await proposer.propose_tracks(PlanDecision(), _constraints())
    assert batch.tracks == []
    # Nothing was dropped, so nothing empties the list but the model itself.
    assert (batch.raw_count, batch.blocklisted, batch.malformed) == (0, 0, 0)


# --- provider fallback (OWNER-13) --------------------------------------------
#
# The retry above is the primary's; this is the one attempt on a second
# provider that follows it, and only when the primary's failure was an outage.

OK_TRACKS = '{"tracks":[{"artist":"A","title":"B"}]}'


def _rate_limited(times: int) -> _FakeLLM:
    """A primary that answers every attempt with a 429 — the outage class."""
    return _FakeLLM([_RateLimitError("Rate limit reached.")] * times)


@pytest.fixture
def no_sleep(monkeypatch):
    """Retry backoff is exercised by the tests above; here it is dead time."""
    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)


@pytest.fixture
def fallback_llm(monkeypatch):
    """Install a scripted fallback provider — or None for "none configured" —
    and record every lookup, so a test can tell an unconfigured fallback from
    one that was never consulted at all."""
    lookups: list[str] = []

    def install(outcomes: list | None) -> tuple[_FakeLLM | None, list[str]]:
        fake = _FakeLLM(outcomes) if outcomes is not None else None

        def get_fallback(role):
            lookups.append(role)
            return fake

        monkeypatch.setattr(proposer, "get_fallback_llm_for_role", get_fallback)
        return fake, lookups

    return install


async def test_no_configured_fallback_leaves_the_retry_as_the_whole_story(
    monkeypatch, no_sleep, fallback_llm
):
    primary = _rate_limited(2)
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    _, lookups = fallback_llm(None)

    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())

    assert primary.calls == 2
    assert lookups == ["proposer"]
    assert fallback_counts() == {}


async def test_fallback_proposals_go_through_the_same_cleaning(
    monkeypatch, no_sleep, fallback_llm
):
    """The fallback's list goes through the same blocklist/cap cleaning — a
    second provider must not be a way around the listener's own exclusions."""
    primary = _rate_limited(2)
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([
        '{"tracks":[{"artist":"A","title":"B"},{"artist":"Blocked","title":"Song"}]}'
    ])

    batch = await proposer.propose_tracks(
        PlanDecision(), _constraints(blocklist={("blocked", "song")})
    )

    assert primary.calls == 2
    assert fallback.calls == 1
    assert batch.tracks == [ProposedTrack(artist="A", title="B")]
    assert batch.blocklisted == 1
    assert fallback_counts() == {"llm_fallback_proposer": 1}


async def test_fallback_fires_when_the_requested_backoff_skips_the_retry(
    monkeypatch, no_sleep, fallback_llm
):
    """Skipping the retry is still an outage the primary could not serve — the
    stage just declined to wait for it."""
    requested = get_settings().PROPOSER_RETRY_SKIP_ABOVE_SECONDS + 1
    primary = _FakeLLM([_RateLimitError(f"Rate limit reached. Please try again in {requested}s.")])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([OK_TRACKS])

    batch = await proposer.propose_tracks(PlanDecision(), _constraints())

    assert primary.calls == 1
    assert fallback.calls == 1
    assert batch.tracks == [ProposedTrack(artist="A", title="B")]


async def test_a_failing_fallback_leaves_the_typed_failure_untouched(
    monkeypatch, no_sleep, fallback_llm
):
    primary = _rate_limited(2)
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([_RateLimitError("Rate limit reached too.")])

    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())

    assert fallback.calls == 1


async def test_unparseable_output_never_reaches_the_fallback(
    monkeypatch, no_sleep, fallback_llm
):
    """A model that answers unusably is a prompt/contract problem, not an
    outage: swapping models there is a bakeoff question, not a failover.

    This stage is the strict reading of the shared rule, and the single call
    below is why: an unparseable payload raises out of the loop, so there is no
    second attempt for an outage to happen on. Unlike planner and responder,
    the parse-then-429 order does not exist here.
    """
    primary = _FakeLLM(["not json at all"])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    fallback, lookups = fallback_llm([OK_TRACKS])

    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())

    assert primary.calls == 1
    assert fallback.calls == 0
    assert lookups == []
    assert fallback_counts() == {}


async def test_a_refused_request_never_reaches_the_fallback(
    monkeypatch, no_sleep, fallback_llm
):
    """400/401-class and misconfiguration answer the same way everywhere."""
    primary = _FakeLLM([ValueError("bad request")])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    fallback, lookups = fallback_llm([OK_TRACKS])

    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())

    assert primary.calls == 1
    assert fallback.calls == 0
    assert lookups == []


async def test_a_retry_that_dies_refused_still_reaches_the_fallback(
    monkeypatch, no_sleep, fallback_llm
):
    """The outage is what licenses the fallback, and it already happened on the
    first attempt: a provider that answers the retry with a 400 is a primary
    exhausted mid-outage, not a contract problem the second provider shares."""
    primary = _FakeLLM([_RateLimitError("Rate limit reached."), ValueError("bad request")])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([OK_TRACKS])

    batch = await proposer.propose_tracks(PlanDecision(), _constraints())

    assert primary.calls == 2
    assert fallback.calls == 1
    assert batch.tracks == [ProposedTrack(artist="A", title="B")]


async def test_an_outage_then_an_unparseable_answer_ends_the_chain(
    monkeypatch, no_sleep, fallback_llm
):
    """The reversed pair, pinned: the primary answered the retry — badly — so
    the outage no longer licenses anything. An unparseable payload raises
    straight out of the loop, past the fallback gate, and the turn keeps the
    §14 degradation it already earned."""
    primary = _FakeLLM([_RateLimitError("Rate limit reached."), "not json at all"])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    fallback, lookups = fallback_llm([OK_TRACKS])

    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())

    assert primary.calls == 2
    assert fallback.calls == 0
    assert lookups == []
    assert fallback_counts() == {}
