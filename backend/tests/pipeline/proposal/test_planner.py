"""parse_plan coercion and the plan() failure policy. parse_plan is pure, while
plan() runs against a stubbed provider over the test session."""
import asyncio
import json

import pytest

from app.llm.base import LLMResponse
from app.llm.fallback_telemetry import fallback_counts
from app.models.profile import UserProfile
from app.services import planner
from app.services.planner import ScopedValues, TrackFeedback, parse_plan
from app.services.request_telemetry import RequestRecord
from tests._profile_helpers import ensure_user


def _payload(**overrides) -> str:
    """A full valid planner payload; overrides patch top-level or flag fields."""
    flags = {
        "similar_to_artists": [],
        "similar_to_songs": [],
        "more_by_artist": None,
        "exclude_artists": [],
        "exclude_genres": [],
        "genres_wanted": {"values": [], "exclusive": False},
        "countries": {"values": [], "exclusive": False},
        "wants_novelty": False,
        "wants_fresh": False,
    }
    data = {
        "action": "recommend",
        "followup_question": None,
        "feedback_summary": None,
        "track_feedback": [],
        "flags": flags,
    }
    for key, value in overrides.items():
        target = flags if key in flags else data
        target[key] = value
    return json.dumps(data)


def _payload_without_track_feedback() -> str:
    data = json.loads(_payload())
    del data["track_feedback"]
    return json.dumps(data)


# -- parse_plan ------------------------------------------------------------

def test_parse_valid_full_payload():
    raw = _payload(
        similar_to_artists=["Radiohead"],
        similar_to_songs=[{"artist": "Queen", "title": "Bohemian Rhapsody"}],
        exclude_artists=["Coldplay"],
        exclude_genres=["rap"],
        genres_wanted={"values": ["jazz"], "exclusive": True},
        countries={"values": ["Japan"], "exclusive": False},
        wants_novelty=True,
        wants_fresh=True,
    )
    d = parse_plan(raw)
    assert d.action == "recommend"
    assert d.flags.similar_to_artists == ["Radiohead"]
    assert d.flags.similar_to_songs == [{"artist": "Queen", "title": "Bohemian Rhapsody"}]
    assert d.flags.exclude_artists == ["Coldplay"]
    assert d.flags.exclude_genres == ["rap"]
    assert d.flags.genres_wanted == ScopedValues(values=["jazz"], exclusive=True)
    assert d.flags.countries == ScopedValues(values=["Japan"], exclusive=False)
    assert d.flags.wants_novelty and d.flags.wants_fresh
    assert d.fallback_reason is None


@pytest.mark.parametrize(
    "raw_factory,check",
    [
        pytest.param(
            lambda: "Here is the plan:\n```json\n" + _payload() + "\n```",
            lambda d: d.action == "recommend",
            id="tolerates_prose_around_json",
        ),
        pytest.param(
            lambda: _payload(similar_to_artists=["A", "B", "C", "D", "E"]),
            lambda d: d.flags.similar_to_artists == ["A", "B", "C"],
            id="over_limit_lists_keep_the_head",
        ),
        pytest.param(
            lambda: _payload(genres_wanted={"values": [], "exclusive": True}),
            lambda d: d.flags.genres_wanted == ScopedValues(values=[], exclusive=False),
            id="exclusive_with_empty_values_is_inactive",
        ),
    ],
)
def test_parse_plan_coercion(raw_factory, check):
    assert check(parse_plan(raw_factory()))


def test_parse_track_feedback_entries():
    raw = _payload(track_feedback=[
        {"artist": "Slowdive", "title": "Alison", "sentiment": "positive"},
        {"artist": "Duster", "title": "Constellations", "sentiment": "negative"},
    ])
    assert parse_plan(raw).track_feedback == (
        TrackFeedback("Slowdive", "Alison", "positive"),
        TrackFeedback("Duster", "Constellations", "negative"),
    )


@pytest.mark.parametrize(
    "raw_factory,expected",
    [
        pytest.param(
            _payload_without_track_feedback,
            (),
            id="missing_key_is_empty",
        ),
        pytest.param(
            lambda: _payload(track_feedback="loved the second one"),
            (),
            id="non_list_is_empty",
        ),
        pytest.param(
            lambda: _payload(track_feedback=[
                {"artist": "Slowdive", "sentiment": "positive"},
                {"artist": "Duster", "title": "Constellations", "sentiment": "negative"},
            ]),
            (TrackFeedback("Duster", "Constellations", "negative"),),
            id="malformed_entry_dropped_valid_sibling_kept",
        ),
        pytest.param(
            lambda: _payload(track_feedback=[
                {"artist": "Slowdive", "title": "  ", "sentiment": "positive"},
            ]),
            (),
            id="blank_title_is_dropped",
        ),
        pytest.param(
            lambda: _payload(track_feedback=[
                {"artist": "Slowdive", "title": "Alison", "sentiment": "mixed"},
            ]),
            (),
            id="unknown_sentiment_is_dropped",
        ),
        pytest.param(
            lambda: _payload(track_feedback=[
                {"artist": f"Artist {n}", "title": f"Song {n}", "sentiment": "positive"}
                for n in range(4)
            ]),
            tuple(TrackFeedback(f"Artist {n}", f"Song {n}", "positive") for n in range(3)),
            id="over_limit_keeps_the_head",
        ),
    ],
)
def test_track_feedback_is_parsed_leniently(raw_factory, expected):
    """The side field degrades on its own; the plan around it still stands."""
    decision = parse_plan(raw_factory())
    assert decision.track_feedback == expected
    assert decision.action == "recommend"


def test_track_feedback_nested_in_flags_is_read_not_refused():
    """Misfiling the side field inside flags must not cost the turn its plan."""
    data = json.loads(_payload_without_track_feedback())
    data["flags"]["track_feedback"] = [
        {"artist": "Slowdive", "title": "Alison", "sentiment": "positive"}
    ]

    decision = parse_plan(json.dumps(data))

    assert decision.action == "recommend"
    assert decision.track_feedback == (TrackFeedback("Slowdive", "Alison", "positive"),)


@pytest.mark.parametrize("raw", [
    "not json at all",
    json.dumps({"action": "recommend"}),  # no flags object
    _payload(action="ask_followup"),  # missing followup_question
])
def test_unusable_output_raises_for_the_retry_path(raw):
    with pytest.raises(ValueError):
        parse_plan(raw)


# -- plan() failure policy -------------------------------------------------

async def test_a_missing_provider_classifies_as_an_outage(db, monkeypatch):
    """A keyless role raises from get_llm_for_role and must classify as an
    outage rather than escape as an error."""
    def unavailable(role):
        raise ValueError(f"Unknown LLM provider '' for role {role!r}")

    monkeypatch.setattr(planner, "get_llm_for_role", unavailable)

    decision = await planner.plan("plan-session", 1, "me recomenda algo", db)

    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"


class _RateLimitError(Exception):
    """A retryable provider failure: 429 plus the Retry-After the message names,
    since `is_retryable` reads the status a bare Exception lacks."""

    def __init__(self, message: str):
        super().__init__(message)
        self.status_code = 429


class _FakeLLM:
    """Scripted provider: each outcome is an exception to raise or a content
    string to return; prompts are kept for content assertions."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)
        self.calls = 0
        self.prompts: list = []

    async def generate(self, messages, temperature, max_tokens, *, response_format=None):
        self.calls += 1
        self.prompts.append(messages)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResponse(content=outcome)


async def test_track_feedback_is_reported_among_the_active_flags(db, monkeypatch):
    """The action stays whatever the message asked for, so the flag list is
    where a turn's telemetry shows feedback fired."""
    raw = _payload(track_feedback=[
        {"artist": "Slowdive", "title": "Alison", "sentiment": "positive"},
    ])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: _FakeLLM([raw]))
    record = RequestRecord()

    decision = await planner.plan(
        "plan-session-feedback", 1, "adorei a última", db, record
    )

    assert decision.action == "recommend"
    assert decision.track_feedback == (TrackFeedback("Slowdive", "Alison", "positive"),)
    assert record.planner_flags == ["track_feedback"]


async def test_planner_reads_display_text_only(db, monkeypatch):
    """The planner's profile view is the shown summary: never profile_text, the
    proposer's brief, or the avoid list the gates enforce."""
    await ensure_user(db, "plan-profile")
    profile = UserProfile(
        user_id="plan-profile",
        profile_text="full internal profile",
        display_text="Dreamy shoegaze",
        taste_features=json.dumps({"recommendation_brief": "dense brief", "avoid": ["pagode"]}),
    )
    db.add(profile)
    await db.flush()
    fake = _FakeLLM([_payload()])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: fake)

    await planner.plan(profile.id, 1, "me recomenda algo", db)

    user = fake.prompts[0][1].content
    assert "<profile_summary>\nDreamy shoegaze\n</profile_summary>" in user
    assert "full internal profile" not in user and "dense brief" not in user
    assert "pagode" not in user


# -- provider fallback -----------------------------------------------------
#
# The retry above is the primary's; this is the one attempt on a second
# provider that follows it, and only when the primary's failure was an outage.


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

        monkeypatch.setattr(planner, "get_fallback_llm_for_role", get_fallback)
        return fake, lookups

    return install


async def test_no_configured_fallback_leaves_the_retry_as_the_whole_story(
    db, monkeypatch, no_sleep, fallback_llm
):
    """On the default config: two primary attempts, the apology, no marker."""
    primary = _rate_limited(2)
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    _, lookups = fallback_llm(None)

    decision = await planner.plan(
        "plan-session-no-fallback", 1, "me recomenda algo", db
    )

    assert primary.calls == 2
    assert lookups == ["planner"]
    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"
    assert fallback_counts() == {}


async def test_fallback_answers_after_the_primary_exhausts_its_retry(
    db, monkeypatch, no_sleep, fallback_llm
):
    primary = _rate_limited(2)
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([_payload()])

    decision = await planner.plan("plan-session-fallback", 1, "me recomenda algo", db)

    assert primary.calls == 2
    assert fallback.calls == 1
    assert decision.action == "recommend"
    assert decision.fallback_reason is None
    assert fallback_counts() == {"llm_fallback_planner": 1}
