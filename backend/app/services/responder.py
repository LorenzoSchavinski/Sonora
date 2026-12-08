"""Responder LLM call: generation with a typed failure. Three modes share one
call path, differing only in a `_CallSpec`, and every non-usable outcome raises
the same ResponderFailure for the wiring to map to its fixed fallback.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

from app.catalog.search.candidate import CandidateTrack
from app.llm.base import (
    LLMMessage,
    extract_json_object,
    is_retryable,
    retry_delay_seconds,
    strip_code_fence,
)
from app.llm.prompts.chitchat_prompt import build_chitchat_prompt
from app.llm.prompts.responder_prompt import (
    ShortageFacts,
    build_no_candidates_prompt,
    build_responder_prompt,
)
from app.llm.fallback_telemetry import record_fallback
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.services.constraints.model import (
    GroundingContext,
    ResolvedArtist,
    ResponderDirectives,
)
from app.services.planner import PlanFlags
from app.services.request_telemetry import LLMStage, RequestRecord, llm_stage, served

logger = logging.getLogger(__name__)

# Flat wait before the one retry when the provider names no Retry-After.
_RETRY_BACKOFF_SECONDS = 0.2
# Selection + explanation call.
_TEMPERATURE = 0.4
# Thinking models spend part of the budget on reasoning before the JSON.
_MAX_TOKENS = 4096
# Warmer than selection; thinking models spend budget on reasoning.
_CHITCHAT_TEMPERATURE = 0.7
_CHITCHAT_MAX_TOKENS = 1024

T = TypeVar("T")


class ResponderFailure(Exception):
    """The responder produced no usable payload after its one retry."""


@dataclass(frozen=True)
class _CallSpec(Generic[T]):
    """Everything that differs between the responder's modes; ``parse`` returns
    None for a completion the mode cannot use, driving the retry."""

    temperature: float
    max_tokens: int
    response_format: dict | None
    parse: Callable[[object], T | None]


def _response_format(k_deliver: int, *, allow_empty: bool = False) -> dict:
    """Strict json_schema for either structured responder mode."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "responder_recommend",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "message": {"type": "string"},
                    "picks": {
                        "type": "array",
                        "minItems": 0 if allow_empty else 1,
                        "maxItems": k_deliver,
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "integer"},
                                "justification": {"type": "string"},
                            },
                            "required": ["id", "justification"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["message", "picks"],
                "additionalProperties": False,
            },
        },
    }


def _no_candidates_response_format() -> dict:
    """Strict json_schema for the distinct no-candidates mode."""
    response_format = _response_format(0, allow_empty=True)
    response_format["json_schema"]["name"] = "responder_no_candidates"
    return response_format


def _parse_payload(content: object) -> dict | None:
    """json.loads first; extract_json_object only as tolerance for wrappers."""
    if not isinstance(content, str):
        return None
    text = strip_code_fence(content.strip())
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        try:
            value = json.loads(extract_json_object(text))
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


def _parse_text(content: object) -> str | None:
    """Chitchat has no schema: any non-empty completion is the reply itself."""
    if not isinstance(content, str):
        return None
    return content.strip() or None


def _payload_spec(k_deliver: int) -> _CallSpec[dict]:
    return _CallSpec(
        temperature=_TEMPERATURE,
        max_tokens=_MAX_TOKENS,
        response_format=_response_format(k_deliver),
        parse=_parse_payload,
    )


def _no_candidates_spec() -> _CallSpec[dict]:
    return _CallSpec(
        temperature=_TEMPERATURE,
        max_tokens=_MAX_TOKENS,
        response_format=_no_candidates_response_format(),
        parse=_parse_payload,
    )


_CHITCHAT_SPEC: _CallSpec[str] = _CallSpec(
    temperature=_CHITCHAT_TEMPERATURE,
    max_tokens=_CHITCHAT_MAX_TOKENS,
    response_format=None,
    parse=_parse_text,
)


async def _call_fallback(
    messages: list[LLMMessage],
    spec: _CallSpec[T],
    stage: LLMStage,
) -> T | None:
    """One attempt on the responder's configured fallback provider, after the primary
    exhausted its retry on an outage. None means unconfigured or failed too."""
    try:
        # Acquisition inside the guard, as for the primary: a fallback naming a
        # keyless provider fails like the outage it is.
        llm = get_fallback_llm_for_role("responder")
        if llm is None:
            return None
        record_fallback("responder")
        stage.attempts += 1
        stage.fallback = True
        logger.warning("responder falling back to its secondary provider")
        response = await llm.generate(
            messages,
            temperature=spec.temperature,
            max_tokens=spec.max_tokens,
            response_format=spec.response_format,
        )
    except Exception as exc:
        logger.warning("responder fallback provider failed: %s: %s", type(exc).__name__, exc)
        return None
    payload = spec.parse(response.content)
    if payload is None:
        # An unusable fallback answer is still a failed fallback: what broke
        # the turn remains the primary's outage.
        logger.warning("responder fallback payload was unparseable")
        return None
    return payload


async def _call(
    messages: list[LLMMessage], spec: _CallSpec[T], record: RequestRecord | None
) -> tuple[T, bool]:
    """The parsed value plus whether the fallback provider produced it; the
    served-by stamp is the caller's, placed where its mode ACCEPTS the answer."""
    stage = llm_stage(record, "responder")
    # Whether any attempt failed retryable-class. Sticky: a later non-retryable
    # death does not undo it.
    saw_outage = False
    last_failure = "unparseable_output"
    for attempt in (1, 2):
        try:
            stage.attempts += 1
            llm = get_llm_for_role("responder")
            response = await llm.generate(
                messages,
                temperature=spec.temperature,
                max_tokens=spec.max_tokens,
                response_format=spec.response_format,
            )
        except Exception as exc:
            retryable = is_retryable(exc)
            last_failure = "provider_error"
            saw_outage = saw_outage or retryable
            logger.warning(
                "responder attempt %d provider failure: %s: %s",
                attempt, type(exc).__name__, exc,
            )
            # An outage, unlike a refusal, is worth another attempt or another
            # provider.
            if attempt == 1 and retryable:
                delay = retry_delay_seconds(exc, default=_RETRY_BACKOFF_SECONDS)
                # None means the provider asked for longer than the hang-guard
                # cap, so fall through to the fallback instead of retrying.
                if delay is not None:
                    stage.backoff_seconds += delay
                    await asyncio.sleep(delay)
                    continue
            if saw_outage:
                # One guarded fallback attempt, inside the transport handler so a
                # primary that answered off-contract exits below without one.
                payload = await _call_fallback(messages, spec, stage)
                if payload is not None:
                    return payload, True
            raise ResponderFailure(last_failure) from exc
        payload = spec.parse(response.content)
        if payload is not None:
            return payload, False
        logger.warning("responder attempt %d unparseable payload", attempt)
    raise ResponderFailure(last_failure)


def _usable_message(payload: dict) -> str:
    """The payload's message half, stripped, or the typed failure: a blank message
    is not an answer in either strict-schema mode."""
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip():
        raise ResponderFailure("empty_message")
    return message.strip()


def _validate_picks(payload: dict, *, allow_empty: bool) -> None:
    """Enforce the mode-specific pick cardinality after parsing: recommend mode
    needs one pick, no-candidates mode is the only one allowing an empty list."""
    picks = payload.get("picks")
    if not isinstance(picks, list):
        raise ResponderFailure("invalid_picks")
    if allow_empty:
        if picks:
            raise ResponderFailure("unexpected_picks")
    elif not picks:
        raise ResponderFailure("empty_picks")


async def respond(
    user_message: str,
    flags: PlanFlags,
    grounding: GroundingContext,
    candidates: list[CandidateTrack],
    k_deliver: int,
    *,
    focus_artist: ResolvedArtist | None = None,
    novelty: bool = False,
    profile: ResponderDirectives | None = None,
    shortage: ShortageFacts | None = None,
    record: RequestRecord | None = None,
    language: str = "en",
) -> dict:
    """Recommend mode: the payload {"message", "picks"} with a non-blank message.
    Repairing the picks is output_validation's job, never re-asked here."""
    messages = build_responder_prompt(
        user_message,
        flags,
        grounding,
        candidates,
        k_deliver,
        focus_artist=focus_artist,
        novelty=novelty,
        profile=profile,
        shortage=shortage,
        language=language,
    )
    payload, from_fallback = await _call(messages, _payload_spec(k_deliver), record)
    # Acceptance is both halves of the contract, not the parse: the message is
    # normalized in place so the caller's summary is exactly the accepted text.
    _validate_picks(payload, allow_empty=False)
    payload["message"] = _usable_message(payload)
    served(record, "responder", by_fallback=from_fallback)
    logger.info(
        "[responder] mode=recommend picks=%d", len(payload.get("picks") or [])
    )
    logger.debug("[responder] parsed payload: %s", payload)
    return payload


async def respond_no_candidates(
    user_message: str,
    facts: list[str],
    *,
    technical_failure: bool = False,
    record: RequestRecord | None = None,
    language: str = "en",
) -> str:
    """No-candidates mode: the reply message itself, picks schema-pinned to [].
    `technical_failure` switches it from "nothing matched" to "our side broke"."""
    messages = build_no_candidates_prompt(
        user_message, facts, technical_failure=technical_failure, language=language
    )
    payload, from_fallback = await _call(messages, _no_candidates_spec(), record)
    _validate_picks(payload, allow_empty=True)
    message = _usable_message(payload)
    # Acceptance is the non-empty message, not the parse.
    served(record, "responder", by_fallback=from_fallback)
    logger.info(
        "[responder] mode=no-candidates picks=0 technical_failure=%s", technical_failure
    )
    logger.debug("[responder] parsed payload: %s", payload)
    return message


async def respond_chitchat(
    user_message: str,
    recent_messages: list[tuple[str, str]],
    record: RequestRecord | None = None,
    *,
    language: str = "en",
    verdicts: Sequence[tuple[str, str, str]] = (),
    unmatched: int = 0,
    profile_summary: str = "",
) -> str:
    """Chitchat mode: the plain-text reply. Raises ResponderFailure like the
    other modes — the route answers that with its fixed greeting."""
    reply, from_fallback = await _call(
        build_chitchat_prompt(
            user_message, recent_messages, language,
            verdicts=verdicts, unmatched=unmatched, profile_summary=profile_summary,
        ),
        _CHITCHAT_SPEC,
        record,
    )
    # _parse_text already rejected an empty completion, so this is acceptance.
    served(record, "responder", by_fallback=from_fallback)
    logger.info("[responder] mode=chitchat")
    return reply
