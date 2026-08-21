"""Responder LLM call (spec §13, §14): generation with a typed failure.

Three modes share one call path: the two strict-schema recommend modes and
the plain-text chitchat reply (§3.2). What differs between them — generation
params, the provider-side schema, how a raw completion becomes a usable
value — is a `_CallSpec`; the retry, backoff and fallback below are the same
for all of them.

Ports the proposer's retry + response_format pattern: 1 retry on 429/5xx,
backoff sized from the provider's Retry-After header or rate-limit message
(falling back to a flat 0.2 s, bounded by this stage's share of the §14 wall
budget — a request beyond that bound skips the retry entirely);
an unparseable payload also retries once (like the planner) but without
backoff — §14 reserves the backoff for rate/server errors. Every
non-usable outcome — transport exhaustion, post-retry parse failure, or a
payload whose §13 message half is blank — raises the SAME ResponderFailure, so
the route's generic except never sees it; the wiring maps it to the
deterministic English fallback (§13/OWNER-8).

When RESPONDER_FALLBACK_PROVIDER/_MODEL are configured, an exhausted primary
gets one more attempt on that second provider before the failure is raised
(OWNER-13); unconfigured — the default — nothing about the above changes.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

from app.catalog.search.candidate import CandidateTrack
from app.config import get_settings
from app.llm.base import LLMMessage, extract_json_object, is_retryable, retry_delay_seconds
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
from app.services.request_telemetry import (
    LLMStage,
    RequestRecord,
    llm_stage,
    served,
)

logger = logging.getLogger(__name__)
# Flat wait when the provider names no Retry-After of its own; the bounds that
# cap a named one live in config (RESPONDER_RETRY_*).
_RETRY_BACKOFF_SECONDS = 0.2
# Selection + explanation call (doctrine parameter table).
_TEMPERATURE = 0.4
_MAX_TOKENS = 2048
# Chitchat is a couple of sentences with no schema to hold it, so it is warmer
# and much shorter than the selection call.
_CHITCHAT_TEMPERATURE = 0.7
_CHITCHAT_MAX_TOKENS = 256

T = TypeVar("T")


class ResponderFailure(Exception):
    """The responder produced no usable payload after the §14 retry."""


@dataclass(frozen=True)
class _CallSpec(Generic[T]):
    """Everything that differs between the responder's modes. ``parse`` returns
    None for a completion the mode cannot use, which is what drives the
    unparseable-output retry."""

    temperature: float
    max_tokens: int
    response_format: dict | None
    parse: Callable[[object], T | None]


def _response_format(k_deliver: int) -> dict:
    """Strict json_schema mirroring §13's output contract; pick bounds are
    stated in-schema (minItems 0 covers the no-candidates mode)."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "responder_reply",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "message": {"type": "string"},
                    "picks": {
                        "type": "array",
                        "minItems": 0,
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


def _parse_payload(content: object) -> dict | None:
    """json.loads first; extract_json_object only as tolerance for wrappers."""
    if not isinstance(content, str):
        return None
    text = content.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:-1]).strip()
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
    """One attempt on the responder's configured fallback provider (OWNER-13),
    after the primary exhausted its retry on an outage. None means there is no
    fallback configured, or it failed too — either way the caller raises the
    same ResponderFailure it would have raised without the mechanism, and the
    route emits its deterministic English reply.

    Not tried on unparseable primary output: that is a prompt/model-contract
    failure, and whether another model helps or hurts there is a question for
    the bakeoff the §15 activation telemetry is meant to feed.
    """
    try:
        # Provider acquisition is inside the guard, as it is for the primary: a
        # fallback naming a keyless provider fails like the outage it is.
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
        logger.warning("responder fallback provider failed: %s", exc)
        return None
    payload = spec.parse(response.content)
    if payload is None:
        # An unusable answer from the fallback counts as a failed fallback: what
        # broke this turn is still the primary's outage, and that is the failure
        # the caller reports.
        logger.warning("responder fallback payload was unparseable")
        return None
    return payload


async def _call(
    messages: list[LLMMessage], spec: _CallSpec[T], record: RequestRecord | None
) -> tuple[T, bool]:
    """The parsed value plus whether the fallback provider produced it. The §15
    served-by stamp is the caller's, placed where its mode ACCEPTS the answer —
    parse success is not acceptance for every mode (the no-candidates check)."""
    stage = llm_stage(record, "responder")
    # Whether *any* attempt failed retryable-class. Sticky on purpose: a retry
    # that dies non-retryably (a 400 from a provider already degraded) does not
    # turn the turn back into a refusal, and the primary is exhausted either way.
    saw_outage = False
    for attempt in (1, 2):
        try:
            stage.attempts += 1
            response = await get_llm_for_role("responder").generate(
                messages,
                temperature=spec.temperature,
                max_tokens=spec.max_tokens,
                response_format=spec.response_format,
            )
        except Exception as exc:
            logger.warning("responder attempt %d provider failure: %s", attempt, exc)
            # An outage, as opposed to a refusal: the only class of failure
            # worth either another attempt or another provider.
            retryable = is_retryable(exc)
            saw_outage = saw_outage or retryable
            if attempt == 1 and retryable:
                settings = get_settings()
                delay = retry_delay_seconds(
                    exc,
                    default=_RETRY_BACKOFF_SECONDS,
                    max_delay=settings.RESPONDER_RETRY_MAX_DELAY_SECONDS,
                    skip_above=settings.RESPONDER_RETRY_SKIP_ABOVE_SECONDS,
                )
                # None means the requested backoff overruns this stage's bound:
                # fail into the deterministic fallback now rather than spend the
                # wall on a retry the provider would refuse anyway.
                if delay is not None:
                    stage.backoff_seconds += delay
                    await asyncio.sleep(delay)
                    continue
            if saw_outage:
                # The primary is out of attempts against what looks like an
                # outage, so the same prompt may well be answerable elsewhere:
                # one guarded attempt on the fallback provider, with no backoff
                # of its own, before the degradation below.
                #
                # The licensing rule, decided and shared by all three LLM
                # stages: an outage-class failure licenses the fallback only
                # while the primary never gave a usable answer. Here that is
                # structural, and it is the LAST attempt that decides: this gate
                # sits inside the transport handler, so a 429 followed by an
                # unparseable retry exits the loop below and raises
                # `unparseable_output` without ever reaching it. The primary DID
                # answer that time; it answered off-contract, which is a
                # prompt/model question for the bakeoff, not a failover. The
                # reverse order does reach this gate — an unparseable first
                # attempt is retried, and a 429 on the retry leaves the turn
                # with no answer at all (test_responder.py pins both).
                payload = await _call_fallback(messages, spec, stage)
                if payload is not None:
                    return payload, True
            raise ResponderFailure("provider_error") from exc
        payload = spec.parse(response.content)
        if payload is not None:
            return payload, False
        logger.warning("responder attempt %d unparseable payload", attempt)
    raise ResponderFailure("unparseable_output")


def _usable_message(payload: dict) -> str:
    """§13's message half, stripped — or the typed failure.

    A blank message is not an answer in either strict-schema mode. The
    no-candidates mode has nothing else to deliver; the recommend mode would
    ship a backend-templated summary while the §15 row named the model as the
    author of prose it never wrote. The caller's ResponderFailure handling
    covers both: §13 backfill for the picks, the deterministic summary for the
    message, and the row marked degraded.
    """
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip():
        raise ResponderFailure("empty_message")
    return message.strip()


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
) -> dict:
    """Recommend mode: the §13 payload {"message", "picks"}, its message half
    guaranteed non-blank — repair of the picks is output_validation's job,
    never re-asked here. `novelty` is the constraint builder's §5.10 decision,
    not the planner flag (see build_responder_prompt); `profile` is the
    listener's taste as phrasing context (OWNER-14)."""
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
    )
    payload, from_fallback = await _call(messages, _payload_spec(k_deliver), record)
    # Acceptance is both halves of §13's contract, not the parse: the message is
    # normalized in place so the caller's summary is exactly the accepted text,
    # and a payload rejected here credits no one on the §15 record.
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
) -> str:
    """No-candidates mode (OWNER-8): the reply message itself — picks are
    schema-pinned to [] and the message is all this mode exists to produce, so
    a blank one raises the same typed failure as no answer at all.

    `technical_failure` switches the reply from "nothing matched, refine the
    request" to "our side broke, try again" — the pool is empty either way,
    but only one of those is the listener's to fix."""
    messages = build_no_candidates_prompt(
        user_message, facts, technical_failure=technical_failure
    )
    payload, from_fallback = await _call(messages, _payload_spec(0), record)
    message = _usable_message(payload)
    # Acceptance is the non-empty message, not the parse: a blank payload was
    # rejected above and must credit no one on the §15 record.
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
) -> str:
    """Chitchat mode (spec §3.2): the plain-text reply. Raises ResponderFailure
    like the other modes — the route answers that with its fixed greeting."""
    reply, from_fallback = await _call(
        build_chitchat_prompt(user_message, recent_messages), _CHITCHAT_SPEC, record
    )
    # Acceptance: _parse_text already rejects an empty completion, so a reply
    # that got here is the one the listener reads.
    served(record, "responder", by_fallback=from_fallback)
    logger.info("[responder] mode=chitchat")
    return reply
