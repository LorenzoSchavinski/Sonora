"""parse_plan coercion and the plan() failure policy (spec §3.1). parse_plan
is pure — no LLM, no db; plan() is exercised with a stubbed provider over the
test session. Conflict validation moved to test_constraint_builder.py."""
import asyncio
import json

import pytest

from app.config import get_settings
from app.llm.base import LLMResponse
from app.llm.fallback_telemetry import fallback_counts, record_fallback
from app.services import planner
from app.services.memory_service import MemoryService
from app.services.planner import ScopedValues, parse_plan
from app.services.request_telemetry import RequestRecord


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
        "flags": flags,
    }
    for key, value in overrides.items():
        target = flags if key in flags else data
        target[key] = value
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


def test_parse_tolerates_prose_around_json():
    raw = "Here is the plan:\n```json\n" + _payload() + "\n```"
    assert parse_plan(raw).action == "recommend"


def test_over_limit_lists_keep_the_head():
    d = parse_plan(_payload(similar_to_artists=["A", "B", "C", "D", "E"]))
    assert d.flags.similar_to_artists == ["A", "B", "C"]


def test_exclusive_with_empty_values_is_inactive():
    d = parse_plan(_payload(genres_wanted={"values": [], "exclusive": True}))
    assert d.flags.genres_wanted == ScopedValues(values=[], exclusive=False)


def test_song_entries_without_title_are_dropped():
    d = parse_plan(_payload(similar_to_songs=[{"artist": "X", "title": ""}, {"artist": "Y"}]))
    assert d.flags.similar_to_songs == []


@pytest.mark.parametrize("raw", [
    "not json at all",
    "{\"action\": \"dance\"}",  # unknown action
    json.dumps({"flags": {}}),  # no action at all
    json.dumps({"action": "recommend"}),  # no flags object
    json.dumps({"action": "recommend", "flags": []}),  # flags not an object
    _payload(action="ask_followup"),  # missing followup_question
    _payload(action="update_profile"),  # missing feedback_summary
    json.dumps({"action": ["recommend"], "flags": {}}),  # unhashable action (list)
])
def test_unusable_output_raises_for_the_retry_path(raw):
    with pytest.raises(ValueError):
        parse_plan(raw)


# -- plan() failure policy -------------------------------------------------

async def test_missing_provider_falls_back_to_provider_error(db, monkeypatch):
    """A misconfigured/keyless role raises from get_llm_for_role — it must
    classify as an outage (apology), not escape as an error (spec §3.1)."""
    def unavailable(role):
        raise ValueError(f"Unknown LLM provider '' for role {role!r}")

    monkeypatch.setattr(planner, "get_llm_for_role", unavailable)

    decision = await planner.plan("plan-session", "me recomenda algo", db)

    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"
    # Roll back before re-querying: this discards anything left in an open,
    # uncommitted transaction but leaves already-committed rows untouched.
    # If planner.plan()'s `await db.commit()` for the user message were
    # removed, the row would vanish here and the assertion below would fail
    # — a same-session re-query without the rollback would pass either way.
    await db.rollback()
    recent = await MemoryService(db).get_recent_messages("plan-session")
    assert [(m.role, m.content) for m in recent] == [("user", "me recomenda algo")]


class _RateLimitError(Exception):
    """A retryable provider failure: 429 plus the Retry-After the message
    names. The status is what `is_retryable` reads — a bare Exception carries
    none and is (correctly) not retried."""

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


async def test_retry_sleep_reflects_the_parsed_rate_limit_message(db, monkeypatch):
    """The sleep duration must come from retry_delay_seconds parsing the
    provider's message, not the flat _RETRY_BACKOFF_SECONDS default —
    the same policy as proposer.py/responder.py."""
    fake = _FakeLLM([
        _RateLimitError("Rate limit reached. Please try again in 2.5s."),
        _payload(),
    ])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: fake)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    decision = await planner.plan("plan-session-retry", "me recomenda algo", db)

    assert fake.calls == 2
    assert sleeps == [2.5]
    assert decision.action == "recommend"
    assert decision.fallback_reason is None


async def test_plan_publishes_its_active_flags_onto_the_request_record(db, monkeypatch):
    """§15: the record carries which intents fired — flag names only, never the
    user's own strings."""
    fake = _FakeLLM([_payload(
        wants_novelty=True, genres_wanted={"values": ["jazz"], "exclusive": True}
    )])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: fake)
    record = RequestRecord()

    decision = await planner.plan("plan-session-record", "quero jazz", db, record)

    assert decision.action == "recommend"
    assert record.planner_flags == ["genres_wanted", "wants_novelty"]


async def test_parse_failure_retry_has_no_backoff(db, monkeypatch):
    """A bad-output retry (ValueError from parse_plan) is not a rate-limit
    situation — it must not sleep before the second attempt."""
    fake = _FakeLLM(["not json at all", _payload()])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: fake)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    decision = await planner.plan("plan-session-parse-retry", "me recomenda algo", db)

    assert fake.calls == 2
    assert sleeps == []
    assert decision.action == "recommend"


async def test_retry_sleep_is_truncated_to_the_stage_bound(db, monkeypatch):
    """A wait longer than the planner's share of the §14 wall budget is served
    truncated — the retry still happens, just sooner than the provider asked."""
    settings = get_settings()
    requested = (
        settings.PLANNER_RETRY_MAX_DELAY_SECONDS
        + settings.PLANNER_RETRY_SKIP_ABOVE_SECONDS
    ) / 2
    fake = _FakeLLM([
        _RateLimitError(f"Rate limit reached. Please try again in {requested}s."),
        _payload(),
    ])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: fake)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    decision = await planner.plan("plan-session-truncate", "me recomenda algo", db)

    assert fake.calls == 2
    assert sleeps == [settings.PLANNER_RETRY_MAX_DELAY_SECONDS]
    assert decision.action == "recommend"


async def test_backoff_past_the_skip_threshold_falls_back_without_sleeping(
    db, monkeypatch, fallback_llm
):
    """Far past the bound, the truncated retry would only draw a second 429:
    the §3.1 provider fallback is worth more than the wall time it costs."""
    requested = get_settings().PLANNER_RETRY_SKIP_ABOVE_SECONDS + 1
    fake = _FakeLLM([_RateLimitError(f"Rate limit reached. Please try again in {requested}s.")])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: fake)
    # This is an outage, so the call reaches the fallback lookup: pin it to
    # "none configured" instead of whatever the ambient .env happens to hold.
    fallback_llm(None)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    decision = await planner.plan("plan-session-skip", "me recomenda algo", db)

    assert fake.calls == 1
    assert sleeps == []
    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"


async def test_non_retryable_provider_error_falls_back_without_a_second_call(
    db, monkeypatch
):
    """A refused request (400/401-class, or a misconfigured role) answers the
    same way next time. The planner used to retry every exception, spending a
    second call and its backoff on a certain second failure."""
    fake = _FakeLLM([ValueError("bad request")])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: fake)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    decision = await planner.plan("plan-session-non-retryable", "me recomenda algo", db)

    assert fake.calls == 1
    assert sleeps == []
    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"


# -- provider fallback (OWNER-13) ------------------------------------------
#
# The retry above is the primary's; this is the one attempt on a second
# provider that follows it, and only when the primary's failure was an outage.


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

        monkeypatch.setattr(planner, "get_fallback_llm_for_role", get_fallback)
        return fake, lookups

    return install


async def test_no_configured_fallback_leaves_the_retry_as_the_whole_story(
    db, monkeypatch, no_sleep, fallback_llm
):
    """Default config: two primary attempts, the §3.1 apology, no marker."""
    primary = _rate_limited(2)
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    _, lookups = fallback_llm(None)

    decision = await planner.plan("plan-session-no-fallback", "me recomenda algo", db)

    assert primary.calls == 2
    assert lookups == ["planner"]
    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"
    assert fallback_counts() == {}


async def test_the_turn_starts_with_a_clean_fallback_tally(db, monkeypatch):
    """§15 counts are per turn, and the turn starts here — this is the call that
    persists the user message. Two turns in one task share a context, so without
    the reset the second one's funnel would be billed for the first one's
    fallbacks."""
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: _FakeLLM([_payload()]))
    record_fallback("responder")  # a previous turn's activation

    await planner.plan("plan-session-reset", "me recomenda algo", db)

    assert fallback_counts() == {}


async def test_fallback_answers_after_the_primary_exhausts_its_retry(
    db, monkeypatch, no_sleep, fallback_llm
):
    primary = _rate_limited(2)
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([_payload()])

    decision = await planner.plan("plan-session-fallback", "me recomenda algo", db)

    assert primary.calls == 2
    assert fallback.calls == 1
    assert decision.action == "recommend"
    assert decision.fallback_reason is None
    assert fallback_counts() == {"llm_fallback_planner": 1}


async def test_fallback_fires_when_the_requested_backoff_skips_the_retry(
    db, monkeypatch, no_sleep, fallback_llm
):
    """Skipping the retry is still an outage the primary could not serve — the
    stage just declined to wait for it."""
    requested = get_settings().PLANNER_RETRY_SKIP_ABOVE_SECONDS + 1
    primary = _FakeLLM([_RateLimitError(f"Rate limit reached. Please try again in {requested}s.")])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([_payload()])

    decision = await planner.plan("plan-session-fallback-skip", "me recomenda algo", db)

    assert primary.calls == 1
    assert fallback.calls == 1
    assert decision.action == "recommend"


async def test_a_failing_fallback_leaves_the_degradation_untouched(
    db, monkeypatch, no_sleep, fallback_llm
):
    primary = _rate_limited(2)
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([_RateLimitError("Rate limit reached too.")])

    decision = await planner.plan("plan-session-fallback-dead", "me recomenda algo", db)

    assert fallback.calls == 1
    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"


async def test_unusable_output_never_reaches_the_fallback(
    db, monkeypatch, no_sleep, fallback_llm
):
    """A model that answers unusably is a prompt/contract problem, not an
    outage: swapping models there is a bakeoff question, not a failover."""
    primary = _FakeLLM(["not json at all", "still not json"])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, lookups = fallback_llm([_payload()])

    decision = await planner.plan("plan-session-fallback-parse", "me recomenda algo", db)

    assert primary.calls == 2
    assert fallback.calls == 0
    assert lookups == []
    assert decision.action == "ask_followup"
    assert decision.fallback_reason == "invalid_output"
    assert fallback_counts() == {}


async def test_a_refused_request_never_reaches_the_fallback(
    db, monkeypatch, no_sleep, fallback_llm
):
    """400/401-class and misconfiguration answer the same way everywhere."""
    primary = _FakeLLM([ValueError("bad request")])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, lookups = fallback_llm([_payload()])

    decision = await planner.plan("plan-session-fallback-refused", "me recomenda algo", db)

    assert primary.calls == 1
    assert fallback.calls == 0
    assert lookups == []
    assert decision.action == "chitchat"
    assert decision.fallback_reason == "provider_error"


async def test_a_retry_that_dies_refused_still_reaches_the_fallback(
    db, monkeypatch, no_sleep, fallback_llm
):
    """An outage licenses the fallback only while the primary never gave a
    usable answer, and both halves hold here: the outage already happened on the
    first attempt, and a provider that answers the retry with a 400 gave no
    answer either — that is a primary exhausted mid-outage, not a contract
    problem the second provider shares.

    (Deliberate change: the docstring used to stop at "the outage is what
    licenses the fallback", which reads as unconditional and is contradicted by
    the reversed pair below.)
    """
    primary = _FakeLLM([_RateLimitError("Rate limit reached."), ValueError("bad request")])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([_payload()])

    decision = await planner.plan("plan-session-fallback-mixed", "me recomenda algo", db)

    assert primary.calls == 2
    assert fallback.calls == 1
    assert decision.action == "recommend"
    assert decision.fallback_reason is None


async def test_an_outage_then_an_unusable_answer_ends_the_chain(
    db, monkeypatch, no_sleep, fallback_llm
):
    """The reversed pair, pinned: the primary answered the retry — badly — so
    the outage no longer licenses anything. A contract failure is a bakeoff
    question, and it is the last thing this turn learned about the primary, so
    the §3.1 invalid-output degradation stands and the second provider is never
    asked."""
    primary = _FakeLLM([_RateLimitError("Rate limit reached."), "not json at all"])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, lookups = fallback_llm([_payload()])

    decision = await planner.plan("plan-session-fallback-reversed", "me recomenda algo", db)

    assert primary.calls == 2
    assert fallback.calls == 0
    assert lookups == []
    assert decision.action == "ask_followup"
    assert decision.fallback_reason == "invalid_output"
    assert fallback_counts() == {}


async def test_an_unusable_answer_then_an_outage_still_reaches_the_fallback(
    db, monkeypatch, no_sleep, fallback_llm
):
    """The same pair the other way round, pinned so the asymmetry is a decision
    rather than a side effect of `last_failure` holding only the last attempt.
    The rule is about the primary's LAST word: the retry after the unusable
    answer died without answering, so the turn holds nothing a second provider
    could not improve on."""
    primary = _FakeLLM(["not json at all", _RateLimitError("Rate limit reached.")])
    monkeypatch.setattr(planner, "get_llm_for_role", lambda role: primary)
    fallback, _ = fallback_llm([_payload()])

    decision = await planner.plan("plan-session-fallback-parse-then-429", "me recomenda algo", db)

    assert primary.calls == 2
    assert fallback.calls == 1
    assert decision.action == "recommend"
    assert decision.fallback_reason is None
    assert fallback_counts() == {"llm_fallback_planner": 1}
