"""Proposer: response envelope parsing, blocklist filtering, retry policy.

The schema wraps the track array in a top-level object because some
OpenAI-compatible providers reject a bare array under strict json_schema mode.
"""
import asyncio

import pytest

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
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=blocklist or set(),
            profile_grounded_only=False,
            fresh_instruction=False,
            desired_count=desired_count,
        ),
    )


@pytest.mark.parametrize(
    "content,expected",
    [
        pytest.param(
            '{"tracks":[{"artist":"Miles Davis","title":"So What"}]}',
            [{"artist": "Miles Davis", "title": "So What"}],
            id="unwraps_the_object_envelope",
        ),
        pytest.param(
            '[{"artist":"Miles Davis","title":"So What"}]',
            [{"artist": "Miles Davis", "title": "So What"}],
            id="tolerates_a_bare_array",
        ),
        pytest.param(
            '```json\n{"tracks":[{"artist":"A","title":"B"}]}\n```',
            [{"artist": "A", "title": "B"}],
            id="strips_markdown_fences",
        ),
        pytest.param('{"other":[]}', None, id="rejects_missing_tracks_key"),
        pytest.param("not json", None, id="rejects_invalid_json"),
    ],
)
def test_parse_tracks(content, expected):
    assert _parse_tracks(content) == expected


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
    # The drop reasons are counted apart, so downstream can say why a proposal
    # list came back empty rather than only that it did.
    assert (batch.raw_count, batch.blocklisted, batch.malformed) == (6, 1, 3)


def test_clean_tracks_drops_a_blocklisted_track_named_in_the_other_script():
    """The blocklist row was persisted under the romanized credit and the
    proposer named the track natively, so the no-repeat rule spans both."""
    constraints = _constraints(blocklist={("tokyo tefutefu", "misery")})
    raw = [
        {"artist": "TOKYOてふてふ", "title": "Misery"},
        {"artist": "TOKYOてふてふ", "title": "Another Song"},
    ]
    batch = _clean_tracks(raw, constraints)
    assert batch.tracks == [ProposedTrack(artist="TOKYOてふてふ", title="Another Song")]
    assert batch.blocklisted == 1


def test_clean_tracks_caps_at_desired_count():
    constraints = _constraints(desired_count=2)
    raw = [{"artist": f"Artist {i}", "title": f"Song {i}"} for i in range(5)]
    batch = _clean_tracks(raw, constraints)
    assert len(batch.tracks) == 2
    # Entries past the cap were never wanted, so they are not losses.
    assert (batch.blocklisted, batch.malformed) == (0, 0)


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


# --- typed failure -----------------------------------------------------
#
# The pipeline reads `proposed == 0` as a shortage the listener caused, so a
# dead proposer has to arrive as its own exception.


async def test_non_retryable_provider_error_raises_without_a_second_attempt(monkeypatch):
    fake = _FakeLLM([ValueError("bad request")])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())
    assert fake.calls == 1


async def test_a_valid_empty_proposal_is_not_a_failure(monkeypatch):
    """The model answered and proposed nothing that survived cleaning, which is
    a legitimate empty result rather than a failure."""
    fake = _FakeLLM(['{"tracks":[]}'])
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: fake)
    batch = await proposer.propose_tracks(PlanDecision(), _constraints())
    assert batch.tracks == []
    # Nothing was dropped, so nothing empties the list but the model itself.
    assert (batch.raw_count, batch.blocklisted, batch.malformed) == (0, 0, 0)


# --- provider fallback -------------------------------------------------------
#
# The retry above is the primary's; this is the one attempt on a second
# provider that follows it, and only when the primary's failure was an outage.

OK_TRACKS = '{"tracks":[{"artist":"A","title":"B"}]}'


def _rate_limited(times: int) -> _FakeLLM:
    """A primary that answers every attempt with a 429, the outage class."""
    return _FakeLLM([_RateLimitError("Rate limit reached.")] * times)


@pytest.fixture
def no_sleep(monkeypatch):
    """Retry backoff is exercised above, so here it is dead time."""
    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)


@pytest.fixture
def fallback_llm(monkeypatch):
    """Install a scripted fallback provider, or None for none configured, and
    record every lookup so an unconfigured fallback is distinguishable from an
    unconsulted one."""
    lookups: list[str] = []

    def install(outcomes: list | None) -> tuple[_FakeLLM | None, list[str]]:
        fake = _FakeLLM(outcomes) if outcomes is not None else None

        def get_fallback(role):
            lookups.append(role)
            return fake

        monkeypatch.setattr(proposer, "get_fallback_llm_for_role", get_fallback)
        return fake, lookups

    return install


async def test_the_typed_failure_survives_an_absent_fallback(
    monkeypatch, no_sleep, fallback_llm
):
    primary = _rate_limited(2)
    monkeypatch.setattr(proposer, "get_llm_for_role", lambda role: primary)
    fallback, lookups = fallback_llm(None)

    with pytest.raises(ProposerFailure):
        await proposer.propose_tracks(PlanDecision(), _constraints())

    assert primary.calls == 2
    assert lookups == ["proposer"]
    assert fallback_counts() == {}


async def test_fallback_proposals_go_through_the_same_cleaning(
    monkeypatch, no_sleep, fallback_llm
):
    """The fallback's list goes through the same cleaning, so a second provider
    is no way around the listener's own exclusions."""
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


async def test_unparseable_output_never_reaches_the_fallback(
    monkeypatch, no_sleep, fallback_llm
):
    """A model that answers unusably is a contract problem rather than an
    outage.

    Here an unparseable payload raises straight out of the loop, so unlike the
    planner and responder there is no second attempt for an outage to land on.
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


