"""Responder call + prompt (spec §13, §14, OWNER-7/8): both prompt modes,
strict response_format shape, the 429/5xx retry, and the typed failure on
transport exhaustion and post-retry unparseable payloads."""
import asyncio
import logging

import pytest

from app.catalog.search.candidate import CandidateTrack
from app.config import get_settings
from app.llm.base import LLMResponse
from app.llm.fallback_telemetry import fallback_counts
from app.llm.prompts.responder_prompt import (
    ShortageFacts,
    build_no_candidates_prompt,
    build_responder_prompt,
)
from app.services import responder
from app.services.constraints.model import GroundingContext, ResolvedArtist, ResolvedSong
from app.services.planner import PlanFlags

OK_PAYLOAD = '{"message": "aqui vai", "picks": [{"id": 1, "justification": "ok"}]}'


def _candidate(**overrides) -> CandidateTrack:
    values = dict(
        source="deezer",
        source_id="1",
        title="Song A",
        artist="Artist A",
        release_year=2020,
        country="br",
        genres=["Rock"],
        tags=["indie rock"],
        score_band="high",
        roles=["explicit_genre_match"],
    )
    values.update(overrides)
    return CandidateTrack(**values)


def _grounding(**overrides) -> GroundingContext:
    values = dict(seed_artists=[], seed_songs=[], hints=[])
    values.update(overrides)
    return GroundingContext(**values)


def _prompt_text(messages) -> str:
    return "\n\n".join(m.content for m in messages)


class _StatusError(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"status {status_code}")
        self.status_code = status_code


class _FakeLLM:
    """Scripted provider: each outcome is an exception to raise or a content
    string to return; every call's kwargs are captured for assertions."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)
        self.calls: list[dict] = []

    async def generate(self, messages, temperature, max_tokens, *, response_format=None):
        self.calls.append({
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": response_format,
        })
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResponse(content=outcome)


@pytest.fixture
def fake_llm(monkeypatch):
    def install(outcomes: list) -> _FakeLLM:
        fake = _FakeLLM(outcomes)
        monkeypatch.setattr(responder, "get_llm_for_role", lambda role: fake)
        monkeypatch.setattr(responder, "_RETRY_BACKOFF_SECONDS", 0)
        return fake
    return install


# --- prompt: recommend mode -------------------------------------------------

def test_candidate_lines_carry_id_year_country_band_and_roles():
    messages = build_responder_prompt(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )
    assert (
        '1. "Song A" — Artist A (2020) [genres:rock, indie rock] [country:BR] '
        "[band:high] [roles:explicit_genre_match]"
    ) in messages[1].content


def test_recommend_prompt_states_the_binding_rules():
    text = _prompt_text(
        build_responder_prompt("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    )
    assert "Respond ONLY with valid JSON" in text
    assert "must NOT name or list any track title" in text
    assert "language of the listener's request" in text
    assert "unverified_genre" in text and "unverified_country" in text
    assert "180 characters" in text
    assert "1 to 5 picks" in text


def test_interpretation_note_is_disclosed():
    song = ResolvedSong(
        query_artist=None,
        query_title="One",
        resolved=True,
        canonical_title="One",
        artist_name="Metallica",
        interpretation_note="assumed 'One' by Metallica",
    )
    text = _prompt_text(
        build_responder_prompt(
            "toca one", PlanFlags(), _grounding(seed_songs=[song]), [_candidate()], 5
        )
    )
    assert "assumed 'One' by Metallica" in text
    assert "Disclose this interpretation" in text


def test_unresolved_seed_gets_a_hedge_line():
    artist = ResolvedArtist(query="Banda Obscura", resolved=False)
    text = _prompt_text(
        build_responder_prompt(
            "tipo Banda Obscura",
            PlanFlags(),
            _grounding(seed_artists=[artist]),
            [_candidate()],
            5,
        )
    )
    assert '"Banda Obscura" could not be found' in text


def test_focus_mode_frames_the_discography():
    focus = ResolvedArtist(query="mishima", resolved=True, canonical_name="Kundaimon")
    text = _prompt_text(
        build_responder_prompt(
            "mais do artista",
            PlanFlags(),
            _grounding(),
            [_candidate()],
            5,
            focus_artist=focus,
        )
    )
    assert "Focus mode: every candidate is by Kundaimon" in text
    assert "within that discography" in text


def test_seed_artist_background_is_hedged_with_members():
    artist = ResolvedArtist(
        query="Radiohead", resolved=True, canonical_name="Radiohead",
        members=["Thom Yorke", "Jonny Greenwood"],
    )
    text = _prompt_text(
        build_responder_prompt(
            "tipo Radiohead", PlanFlags(), _grounding(seed_artists=[artist]),
            [_candidate()], 5,
        )
    )
    assert "Unverified background on Radiohead: members reported as" in text
    assert "Thom Yorke, Jonny Greenwood" in text
    assert "Hedge any reference to this." in text


def test_seed_artist_background_is_hedged_with_bio_when_no_members():
    artist = ResolvedArtist(
        query="Radiohead", resolved=True, canonical_name="Radiohead",
        bio="An English rock band.",
    )
    text = _prompt_text(
        build_responder_prompt(
            "tipo Radiohead", PlanFlags(), _grounding(seed_artists=[artist]),
            [_candidate()], 5,
        )
    )
    assert "Unverified background on Radiohead: An English rock band." in text


def test_focus_artist_background_is_hedged():
    focus = ResolvedArtist(
        query="mishima", resolved=True, canonical_name="Kundaimon",
        members=["Member A"],
    )
    text = _prompt_text(
        build_responder_prompt(
            "mais do artista", PlanFlags(), _grounding(), [_candidate()], 5,
            focus_artist=focus,
        )
    )
    assert "Unverified background on Kundaimon: members reported as Member A." in text


def test_members_and_bio_both_render_when_both_present():
    # §5.1/§5.3 gap-fill fix: Discogs members no longer null out a Last.fm
    # bio, so both can coexist — both render as separate context lines.
    artist = ResolvedArtist(
        query="Radiohead", resolved=True, canonical_name="Radiohead",
        bio="An English rock band.", members=["Thom Yorke"],
    )
    text = _prompt_text(
        build_responder_prompt(
            "tipo Radiohead", PlanFlags(), _grounding(seed_artists=[artist]),
            [_candidate()], 5,
        )
    )
    assert "Unverified background on Radiohead: members reported as Thom Yorke." in text
    assert "Unverified background on Radiohead: An English rock band." in text


def test_no_background_line_when_absent():
    artist = ResolvedArtist(query="Radiohead", resolved=True, canonical_name="Radiohead")
    text = _prompt_text(
        build_responder_prompt(
            "tipo Radiohead", PlanFlags(), _grounding(seed_artists=[artist]),
            [_candidate()], 5,
        )
    )
    assert "Unverified background" not in text


def test_system_prompt_hedges_background_distinct_from_gate_verified_data():
    text = _prompt_text(
        build_responder_prompt("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    )
    assert "according to available background information" in text
    assert "never stated as verified fact" in text


def test_novelty_and_fresh_framing_lines():
    # `novelty` is the constraint builder's §5.10 decision, not the flag: the
    # prompt renders the departure framing only when the builder kept it.
    flags = PlanFlags(wants_novelty=True, wants_fresh=True)
    text = _prompt_text(
        build_responder_prompt(
            "algo novo", flags, _grounding(), [_candidate()], 5, novelty=True
        )
    )
    assert "departures from the listener's" in text
    assert "variation inside the listener's" in text


def test_shortage_instruction_is_mandatory_and_only_present_when_passed():
    args = ("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    with_shortage = _prompt_text(
        build_responder_prompt(*args, shortage=ShortageFacts(found=2, facts=["cause A"]))
    )
    without = _prompt_text(build_responder_prompt(*args))
    assert "MANDATORY" in with_shortage
    assert "only 2 track(s) were found" in with_shortage
    assert "cause A" in with_shortage
    assert "MANDATORY" not in without


# --- prompt: no-candidates mode (OWNER-8) -----------------------------------

def test_no_candidates_prompt_carries_facts_and_pins_picks_empty():
    text = _prompt_text(
        build_no_candidates_prompt("só forró da Islândia", ["No artist matched country IS."])
    )
    assert '"picks" MUST be exactly the empty array' in text
    assert "- No artist matched country IS." in text
    assert "ONE short refinement question" in text
    assert "language of the listener's request" in text


def test_no_candidates_prompt_technical_mode_owns_the_failure():
    """A dead proposer or an unreachable catalog is our breakage: the reply
    must not send the listener off to broaden a search that never ran."""
    text = _prompt_text(
        build_no_candidates_prompt(
            "só forró da Islândia",
            ["All 8 catalog lookups failed with a technical error."],
            technical_failure=True,
        )
    )
    assert '"picks" MUST be exactly the empty array' in text
    assert "- All 8 catalog lookups failed with a technical error." in text
    assert "technical" in text
    assert "try the same request again" in text
    assert "refinement question" not in text
    assert "in need of broadening" in text  # the rule forbidding that framing


# --- call: schema, params, retry, typed failure ------------------------------

async def test_respond_sends_strict_schema_and_budgeted_params(fake_llm):
    fake = fake_llm([OK_PAYLOAD])
    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )
    assert payload["picks"][0]["id"] == 1
    call = fake.calls[0]
    assert call["temperature"] == 0.4
    assert call["max_tokens"] == 2048
    schema = call["response_format"]["json_schema"]
    assert call["response_format"]["type"] == "json_schema"
    assert schema["strict"] is True
    picks = schema["schema"]["properties"]["picks"]
    assert picks["minItems"] == 0
    assert picks["maxItems"] == 5
    assert picks["items"]["properties"]["id"]["type"] == "integer"
    assert picks["items"]["additionalProperties"] is False
    assert schema["schema"]["additionalProperties"] is False
    assert schema["schema"]["required"] == ["message", "picks"]


async def test_respond_logs_parsed_payload_at_debug(fake_llm, caplog):
    fake_llm([OK_PAYLOAD])
    with caplog.at_level(logging.DEBUG, logger="app.services.responder"):
        payload = await responder.respond(
            "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
        )
    assert payload["message"] == "aqui vai"
    assert "[responder] parsed payload:" in caplog.text


async def test_no_candidates_mode_returns_the_message_and_caps_picks_at_zero(fake_llm):
    fake = fake_llm(['{"message": "nada encontrado", "picks": []}'])
    message = await responder.respond_no_candidates("só vaporwave amish", ["fact"])
    assert message == "nada encontrado"
    picks = fake.calls[0]["response_format"]["json_schema"]["schema"]["properties"]["picks"]
    assert picks["maxItems"] == 0
    assert "in need of broadening" not in fake.calls[0]["messages"][0].content


async def test_an_empty_no_candidates_message_raises_the_typed_failure(fake_llm):
    """The message is all this mode exists to produce: a payload that parses but
    says nothing is no answer, and the §12 caller degrades to its deterministic
    template exactly as it does when the provider never answered."""
    fake_llm(['{"message": "   ", "picks": []}'])
    with pytest.raises(responder.ResponderFailure):
        await responder.respond_no_candidates("só vaporwave amish", ["fact"])


async def test_a_blank_recommend_message_raises_the_typed_failure(fake_llm):
    """§13's answer is both halves. Picks beside a blank message would ship a
    backend-templated summary the model never wrote — so the payload is rejected
    whole, and the caller's §13 backfill covers the picks the same way it covers
    a provider that never answered."""
    fake = fake_llm(['{"message": "   ", "picks": [{"id": 1, "justification": "ok"}]}'])
    with pytest.raises(responder.ResponderFailure):
        await responder.respond(
            "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
        )
    assert len(fake.calls) == 1  # off-contract, not unparseable: no retry


async def test_no_candidates_mode_threads_the_technical_flag_to_the_prompt(fake_llm):
    fake = fake_llm(['{"message": "problema técnico", "picks": []}'])
    await responder.respond_no_candidates(
        "só vaporwave amish", ["fact"], technical_failure=True
    )
    assert "in need of broadening" in fake.calls[0]["messages"][0].content


async def test_retries_once_on_429_then_succeeds(fake_llm):
    fake = fake_llm([_StatusError(429), OK_PAYLOAD])
    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )
    assert payload["message"] == "aqui vai"
    assert len(fake.calls) == 2


async def test_retry_sleep_reflects_the_parsed_rate_limit_message(fake_llm, monkeypatch):
    """The sleep duration must come from retry_delay_seconds parsing the
    provider's message, not the flat _RETRY_BACKOFF_SECONDS default."""
    error = _StatusError(429)
    error.args = ("Rate limit reached. Please try again in 2.5s.",)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    fake = fake_llm([error, OK_PAYLOAD])
    await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    assert len(fake.calls) == 2
    assert sleeps == [2.5]


async def test_retry_sleep_is_truncated_to_the_stage_bound(fake_llm, monkeypatch):
    """A wait longer than the responder's share of the §14 wall budget is served
    truncated — the retry still happens, just sooner than the provider asked."""
    settings = get_settings()
    requested = (
        settings.RESPONDER_RETRY_MAX_DELAY_SECONDS
        + settings.RESPONDER_RETRY_SKIP_ABOVE_SECONDS
    ) / 2
    error = _StatusError(429)
    error.args = (f"Rate limit reached. Please try again in {requested}s.",)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    fake = fake_llm([error, OK_PAYLOAD])
    await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    assert len(fake.calls) == 2
    assert sleeps == [settings.RESPONDER_RETRY_MAX_DELAY_SECONDS]


async def test_backoff_past_the_skip_threshold_fails_without_sleeping(
    fake_llm, monkeypatch, fallback_llm
):
    """Far past the bound, the truncated retry would only draw a second 429:
    raise the typed failure now and leave the wall budget to the fallback."""
    requested = get_settings().RESPONDER_RETRY_SKIP_ABOVE_SECONDS + 1
    error = _StatusError(429)
    error.args = (f"Rate limit reached. Please try again in {requested}s.",)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    # This is an outage, so the call reaches the fallback lookup: pin it to
    # "none configured" instead of whatever the ambient .env happens to hold.
    fallback_llm(None)
    fake = fake_llm([error, OK_PAYLOAD])
    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    assert len(fake.calls) == 1
    assert sleeps == []


async def test_retries_once_on_5xx_then_succeeds(fake_llm):
    fake = fake_llm([_StatusError(503), OK_PAYLOAD])
    await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    assert len(fake.calls) == 2


async def test_non_retryable_error_raises_the_typed_failure_without_retry(fake_llm):
    fake = fake_llm([_StatusError(400)])
    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    assert len(fake.calls) == 1


async def test_unparseable_after_retry_raises_the_same_typed_failure(fake_llm):
    fake = fake_llm(["not json at all", "['also', 'not', 'an', 'object']"])
    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    assert len(fake.calls) == 2


async def test_second_provider_failure_raises_the_typed_failure(fake_llm, fallback_llm):
    # Both attempts are outages, so the fallback lookup runs: pin it to "none
    # configured" instead of whatever the ambient .env happens to hold.
    fallback_llm(None)
    fake = fake_llm([_StatusError(429), _StatusError(503)])
    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)
    assert len(fake.calls) == 2


async def test_wrapped_json_is_recovered_via_extract_json_object(fake_llm):
    fake_llm([f"Sure! Here it is: {OK_PAYLOAD} enjoy."])
    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )
    assert payload["message"] == "aqui vai"


# --- call: provider fallback (OWNER-13) --------------------------------------
#
# The retry above is the primary's; this is the one attempt on a second
# provider that follows it, and only when the primary's failure was an outage.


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

        monkeypatch.setattr(responder, "get_fallback_llm_for_role", get_fallback)
        return fake, lookups

    return install


async def test_no_configured_fallback_leaves_the_retry_as_the_whole_story(
    fake_llm, fallback_llm
):
    primary = fake_llm([_StatusError(429), _StatusError(503)])
    _, lookups = fallback_llm(None)

    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)

    assert len(primary.calls) == 2
    assert lookups == ["responder"]
    assert fallback_counts() == {}


async def test_fallback_answers_after_the_primary_exhausts_its_retry(
    fake_llm, fallback_llm
):
    primary = fake_llm([_StatusError(429), _StatusError(503)])
    fallback, _ = fallback_llm([OK_PAYLOAD])

    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )

    assert len(primary.calls) == 2
    assert payload["message"] == "aqui vai"
    # Same strict schema and budgeted params as the primary: a fallback that
    # answered off-contract would be worse than no fallback.
    call = fallback.calls[0]
    assert (call["temperature"], call["max_tokens"]) == (0.4, 2048)
    assert call["response_format"]["json_schema"]["schema"]["properties"]["picks"]["maxItems"] == 5
    assert fallback_counts() == {"llm_fallback_responder": 1}


async def test_fallback_fires_when_the_requested_backoff_skips_the_retry(
    fake_llm, fallback_llm
):
    """Skipping the retry is still an outage the primary could not serve — the
    stage just declined to wait for it."""
    requested = get_settings().RESPONDER_RETRY_SKIP_ABOVE_SECONDS + 1
    error = _StatusError(429)
    error.args = (f"Rate limit reached. Please try again in {requested}s.",)
    primary = fake_llm([error])
    fallback, _ = fallback_llm([OK_PAYLOAD])

    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )

    assert len(primary.calls) == 1
    assert len(fallback.calls) == 1
    assert payload["message"] == "aqui vai"


async def test_a_failing_fallback_leaves_the_typed_failure_untouched(
    fake_llm, fallback_llm
):
    fake_llm([_StatusError(429), _StatusError(503)])
    fallback, _ = fallback_llm([_StatusError(503)])

    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)

    assert len(fallback.calls) == 1


async def test_an_unparseable_fallback_payload_leaves_the_typed_failure_untouched(
    fake_llm, fallback_llm
):
    fake_llm([_StatusError(429), _StatusError(503)])
    fallback, _ = fallback_llm(["not json at all"])

    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)

    assert len(fallback.calls) == 1


async def test_unparseable_primary_output_never_reaches_the_fallback(
    fake_llm, fallback_llm
):
    """A model that answers unusably is a prompt/contract problem, not an
    outage: swapping models there is a bakeoff question, not a failover."""
    primary = fake_llm(["not json at all", "['also', 'not', 'an', 'object']"])
    fallback, lookups = fallback_llm([OK_PAYLOAD])

    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)

    assert len(primary.calls) == 2
    assert fallback.calls == []
    assert lookups == []
    assert fallback_counts() == {}


async def test_a_refused_request_never_reaches_the_fallback(fake_llm, fallback_llm):
    """400/401-class and misconfiguration answer the same way everywhere."""
    primary = fake_llm([_StatusError(400)])
    fallback, lookups = fallback_llm([OK_PAYLOAD])

    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)

    assert len(primary.calls) == 1
    assert fallback.calls == []
    assert lookups == []


async def test_a_retry_that_dies_refused_still_reaches_the_fallback(
    fake_llm, fallback_llm
):
    """The outage is what licenses the fallback, and it already happened on the
    first attempt: a provider that answers the retry with a 400 is a primary
    exhausted mid-outage, not a contract problem the second provider shares."""
    primary = fake_llm([_StatusError(429), _StatusError(400)])
    fallback, _ = fallback_llm([OK_PAYLOAD])

    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )

    assert len(primary.calls) == 2
    assert len(fallback.calls) == 1
    assert payload["message"] == "aqui vai"


async def test_an_outage_then_an_unparseable_answer_ends_the_chain(
    fake_llm, fallback_llm
):
    """The reversed pair, pinned: the primary answered the retry — badly — so
    the outage no longer licenses anything. The fallback gate sits inside the
    transport handler, so an unparseable second attempt leaves the loop and
    raises `unparseable_output` without ever consulting a second provider."""
    primary = fake_llm([_StatusError(429), "not json at all"])
    fallback, lookups = fallback_llm([OK_PAYLOAD])

    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)

    assert len(primary.calls) == 2
    assert fallback.calls == []
    assert lookups == []
    assert fallback_counts() == {}


async def test_an_unparseable_answer_then_an_outage_still_reaches_the_fallback(
    fake_llm, fallback_llm
):
    """The same pair the other way round, pinned so the asymmetry is a decision
    rather than an accident of where the gate sits. The rule is about the
    primary's LAST word: an unparseable first attempt is retried, and a 429 on
    the retry leaves the turn holding no answer at all — which is exactly what a
    second provider might have."""
    primary = fake_llm(["not json at all", _StatusError(429)])
    fallback, _ = fallback_llm([OK_PAYLOAD])

    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )

    assert len(primary.calls) == 2
    assert len(fallback.calls) == 1
    assert payload["message"] == "aqui vai"
    assert fallback_counts() == {"llm_fallback_responder": 1}
