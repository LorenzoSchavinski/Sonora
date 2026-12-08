"""Responder call and prompt: both prompt modes, the strict response_format
shape, the 429/5xx retry, and the typed failure on transport exhaustion and
post-retry unparseable payloads."""
import pytest

from app.catalog.search.candidate import CandidateTrack
from app.llm.base import LLMResponse
from app.llm.fallback_telemetry import fallback_counts
from app.llm.prompts.responder_prompt import (
    ShortageFacts,
    build_no_candidates_prompt,
    build_responder_prompt,
)
from app.services import responder
from app.services.constraints.model import GroundingContext, ResolvedArtist
from app.services.planner import PlanFlags, ScopedValues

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


def test_candidate_line_keeps_track_and_artist_genres_apart_in_source_order():
    """Track genres render in the order enrichment gave them (MB vote order), then
    tags without the artist's self-tag, and the artist's genres under their own label."""
    candidate = _candidate(
        artist="Ride",
        genres=["dream pop", "britpop"],
        tags=["beach", "90s", "Ride", "shoegaze"],
        artist_genres=["shoegaze", "alternative rock", "neo-psychedelia"],
        artist_tags=["british"],
    )
    messages = build_responder_prompt("quero rock", PlanFlags(), _grounding(), [candidate], 5)
    assert (
        "[genres:dream pop, britpop, beach, 90s, shoegaze] "
        "[artist genres:alternative rock, neo-psychedelia, british] [country:BR]"
    ) in messages[1].content


def test_candidate_line_puts_the_requested_genre_ahead_of_the_cap():
    """A matched genre ranked past either cap would hide why the pick matched."""
    candidate = _candidate(
        genres=[
            "dream pop", "britpop", "indie rock", "jangle pop", "post-rock", "slowcore",
            "noise pop",
        ],
        tags=[],
        artist_genres=["alternative rock", "art rock", "space rock", "shoegaze"],
    )
    flags = PlanFlags(genres_wanted=ScopedValues(values=["shoegaze", "noise pop"]))
    content = build_responder_prompt("shoegaze", flags, _grounding(), [candidate], 5)[1].content
    assert (
        "[genres:noise pop, dream pop, britpop, indie rock, jangle pop, post-rock] "
        "[artist genres:shoegaze, alternative rock, art rock]"
    ) in content


def test_candidate_line_leads_only_with_tags_naming_the_requested_genre():
    """A tag leads when it contains the request ("shoegaze revival" for shoegaze);
    a broader tag never does, so bare "rock" stays behind "j-rock"."""
    candidate = _candidate(
        genres=["rock", "alternative", "shoegaze revival", "j-rock"], tags=[]
    )
    flags = PlanFlags(genres_wanted=ScopedValues(values=["j-rock", "shoegaze"]))
    content = build_responder_prompt("j-rock", flags, _grounding(), [candidate], 5)[1].content
    assert "[genres:shoegaze revival, j-rock, rock, alternative]" in content


@pytest.mark.parametrize(
    "seed_artist_kwargs,expected_fragments",
    [
        pytest.param(
            dict(members=["Thom Yorke", "Jonny Greenwood"]),
            (
                "Unverified background on Radiohead: members reported as",
                "Thom Yorke, Jonny Greenwood",
                "Hedge any reference to this.",
            ),
            id="seed_artist_hedged_with_members",
        ),
        pytest.param(
            dict(),
            ("!Unverified background",),
            id="no_background_line_when_absent",
        ),
    ],
)
def test_seed_artist_background_hedge(seed_artist_kwargs, expected_fragments):
    artist = ResolvedArtist(
        query="Radiohead", resolved=True, canonical_name="Radiohead", **seed_artist_kwargs
    )
    text = _prompt_text(
        build_responder_prompt(
            "tipo Radiohead", PlanFlags(), _grounding(seed_artists=[artist]),
            [_candidate()], 5,
        )
    )
    for fragment in expected_fragments:
        if fragment.startswith("!"):
            assert fragment[1:] not in text
        else:
            assert fragment in text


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


# --- prompt: no-candidates mode ---------------------------------------------

@pytest.mark.parametrize(
    "technical_failure,fact,extra_fragments,forbidden_fragments",
    [
        pytest.param(
            False, "No artist matched country IS.",
            ("ONE short refinement question", "Write the message in English."),
            (),
            id="carries_facts_and_pins_picks_empty",
        ),
        pytest.param(
            True, "All 8 catalog lookups failed with a technical error.",
            (
                "technical",
                "try the same request again",
                "in need of broadening",  # the rule forbidding that framing
            ),
            ("refinement question",),
            id="technical_mode_owns_the_failure",
            # A dead proposer or unreachable catalog is our breakage, so the
            # reply must not send the listener off to broaden a search that
            # never ran.
        ),
    ],
)
def test_no_candidates_prompt(technical_failure, fact, extra_fragments, forbidden_fragments):
    text = _prompt_text(
        build_no_candidates_prompt(
            "só forró da Islândia", [fact], technical_failure=technical_failure
        )
    )
    assert '"picks" MUST be exactly the empty array' in text
    assert f"- {fact}" in text
    for fragment in extra_fragments:
        assert fragment in text
    for fragment in forbidden_fragments:
        assert fragment not in text


# --- call: schema, params, retry, typed failure ------------------------------

async def test_recommend_schema_requires_one_pick(fake_llm):
    fake = fake_llm([OK_PAYLOAD])
    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )
    assert payload["picks"][0]["id"] == 1
    call = fake.calls[0]
    assert call["temperature"] == 0.4
    assert call["max_tokens"] == 4096
    schema = call["response_format"]["json_schema"]
    assert call["response_format"]["type"] == "json_schema"
    assert schema["strict"] is True
    picks = schema["schema"]["properties"]["picks"]
    assert picks["minItems"] == 1
    assert picks["maxItems"] == 5
    assert picks["items"]["properties"]["id"]["type"] == "integer"
    assert picks["items"]["additionalProperties"] is False
    assert schema["schema"]["additionalProperties"] is False
    assert schema["schema"]["required"] == ["message", "picks"]
    assert schema["name"] == "responder_recommend"


async def test_no_candidates_mode_returns_the_message_and_caps_picks_at_zero(fake_llm):
    fake = fake_llm(['{"message": "nada encontrado", "picks": []}'])
    message = await responder.respond_no_candidates("só vaporwave amish", ["fact"])
    assert message == "nada encontrado"
    schema = fake.calls[0]["response_format"]["json_schema"]
    assert schema["schema"]["required"] == ["message", "picks"]
    picks = schema["schema"]["properties"]["picks"]
    assert picks["minItems"] == 0
    assert picks["maxItems"] == 0
    assert schema["schema"]["properties"]["message"]["type"] == "string"
    assert schema["name"] == "responder_no_candidates"
    assert "in need of broadening" not in fake.calls[0]["messages"][0].content


async def test_empty_no_candidates_message_raises_the_typed_failure(fake_llm):
    """The message is all this mode produces, so a payload that parses but says
    nothing degrades to the deterministic template."""
    fake_llm(['{"message": "   ", "picks": []}'])
    with pytest.raises(responder.ResponderFailure):
        await responder.respond_no_candidates("só vaporwave amish", ["fact"])


async def test_blank_recommend_message_raises_the_typed_failure(fake_llm):
    """The answer is both halves, so picks beside a blank message are rejected
    whole and the caller's backfill covers them."""
    fake = fake_llm(['{"message": "   ", "picks": [{"id": 1, "justification": "ok"}]}'])
    with pytest.raises(responder.ResponderFailure):
        await responder.respond(
            "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
        )
    assert len(fake.calls) == 1  # off-contract, not unparseable: no retry


async def test_retries_once_then_succeeds(fake_llm):
    fake = fake_llm([_StatusError(429), OK_PAYLOAD])
    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )
    assert payload["message"] == "aqui vai"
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


async def test_extract_json_object_recovers_wrapped_or_fenced_payloads(fake_llm):
    raw = f"Sure! Here it is: {OK_PAYLOAD} enjoy."
    fake = fake_llm([raw])
    payload = await responder.respond(
        "quero rock", PlanFlags(), _grounding(), [_candidate()], 5
    )
    assert payload["message"] == "aqui vai"
    assert len(fake.calls) == 1  # parsed on the first attempt, no retry burned


# --- call: provider fallback -------------------------------------------------
#
# The retry above is the primary's; this is the one attempt on a second
# provider that follows it, and only when the primary's failure was an outage.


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

        monkeypatch.setattr(responder, "get_fallback_llm_for_role", get_fallback)
        return fake, lookups

    return install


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
    # Same strict schema and params as the primary, since a fallback answering
    # off-contract would be worse than none.
    call = fallback.calls[0]
    first = primary.calls[0]
    assert (call["temperature"], call["max_tokens"]) == (first["temperature"], first["max_tokens"])
    assert call["response_format"]["json_schema"]["schema"]["properties"]["picks"]["maxItems"] == 5
    assert fallback_counts() == {"llm_fallback_responder": 1}


async def test_unparseable_primary_output_never_reaches_the_fallback(
    fake_llm, fallback_llm
):
    """A model that answers unusably is a contract problem rather than an
    outage, so swapping providers would not help."""
    primary = fake_llm(["not json at all", "['also', 'not', 'an', 'object']"])
    fallback, lookups = fallback_llm([OK_PAYLOAD])

    with pytest.raises(responder.ResponderFailure):
        await responder.respond("quero rock", PlanFlags(), _grounding(), [_candidate()], 5)

    assert len(primary.calls) == 2
    assert fallback.calls == []
    assert lookups == []
    assert fallback_counts() == {}


