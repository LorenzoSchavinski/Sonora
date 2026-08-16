"""Responder call + prompt (spec §13, §14, OWNER-7/8): both prompt modes,
strict response_format shape, the 429/5xx retry, and the typed failure on
transport exhaustion and post-retry unparseable payloads."""
import pytest

from app.catalog.search.candidate import CandidateTrack
from app.llm.base import LLMResponse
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


def test_novelty_and_fresh_framing_lines():
    flags = PlanFlags(wants_novelty=True, wants_fresh=True)
    text = _prompt_text(
        build_responder_prompt("algo novo", flags, _grounding(), [_candidate()], 5)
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


async def test_no_candidates_mode_caps_picks_at_zero(fake_llm):
    fake = fake_llm(['{"message": "nada encontrado", "picks": []}'])
    payload = await responder.respond_no_candidates("só vaporwave amish", ["fact"])
    assert payload["picks"] == []
    picks = fake.calls[0]["response_format"]["json_schema"]["schema"]["properties"]["picks"]
    assert picks["maxItems"] == 0


async def test_retries_once_on_429_then_succeeds(fake_llm):
    fake = fake_llm([_StatusError(429), OK_PAYLOAD])
    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )
    assert payload["message"] == "aqui vai"
    assert len(fake.calls) == 2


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


async def test_second_provider_failure_raises_the_typed_failure(fake_llm):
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
