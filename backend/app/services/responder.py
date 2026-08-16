"""Responder LLM call (spec §13, §14): strict-schema generation, typed failure.

Ports the proposer's retry + response_format pattern: 1 retry on 429/5xx with
a 0.2 s backoff; an unparseable payload also retries once (like the planner)
but without backoff — §14 reserves the backoff for rate/server errors. Every
non-usable outcome — transport exhaustion or post-retry parse failure — raises
the SAME ResponderFailure, so the route's generic except never sees it; the
wiring maps it to the deterministic English fallback (§13/OWNER-8).
"""
from __future__ import annotations

import asyncio
import json
import logging

from app.catalog.search.candidate import CandidateTrack
from app.llm.base import LLMMessage, extract_json_object
from app.llm.prompts.responder_prompt import (
    ShortageFacts,
    build_no_candidates_prompt,
    build_responder_prompt,
)
from app.llm.roles import get_llm_for_role
from app.services.constraints.model import GroundingContext, ResolvedArtist
from app.services.planner import PlanFlags

logger = logging.getLogger(__name__)
_RETRY_BACKOFF_SECONDS = 0.2
# Selection + explanation call (doctrine parameter table).
_TEMPERATURE = 0.4
_MAX_TOKENS = 2048


class ResponderFailure(Exception):
    """The responder produced no usable payload after the §14 retry."""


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


def _has_retryable_status(exc: Exception) -> bool:
    statuses = [
        getattr(exc, "status_code", None),
        getattr(exc, "status", None),
        getattr(getattr(exc, "response", None), "status_code", None),
    ]
    return any(
        isinstance(status, int) and (status == 429 or status >= 500)
        for status in statuses
    )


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


async def _call(messages: list[LLMMessage], k_deliver: int) -> dict:
    for attempt in (1, 2):
        try:
            response = await get_llm_for_role("responder").generate(
                messages,
                temperature=_TEMPERATURE,
                max_tokens=_MAX_TOKENS,
                response_format=_response_format(k_deliver),
            )
        except Exception as exc:
            logger.warning("responder attempt %d provider failure: %s", attempt, exc)
            if attempt == 1 and _has_retryable_status(exc):
                await asyncio.sleep(_RETRY_BACKOFF_SECONDS)
                continue
            raise ResponderFailure("provider_error") from exc
        payload = _parse_payload(response.content)
        if payload is not None:
            return payload
        logger.warning("responder attempt %d unparseable payload", attempt)
    raise ResponderFailure("unparseable_output")


async def respond(
    user_message: str,
    flags: PlanFlags,
    grounding: GroundingContext,
    candidates: list[CandidateTrack],
    k_deliver: int,
    *,
    focus_artist: ResolvedArtist | None = None,
    shortage: ShortageFacts | None = None,
) -> dict:
    """Recommend mode: the raw §13 payload {"message", "picks"} — repair is
    output_validation's job, never re-asked here."""
    messages = build_responder_prompt(
        user_message,
        flags,
        grounding,
        candidates,
        k_deliver,
        focus_artist=focus_artist,
        shortage=shortage,
    )
    payload = await _call(messages, k_deliver)
    logger.info(
        "[responder] mode=recommend picks=%d", len(payload.get("picks") or [])
    )
    return payload


async def respond_no_candidates(user_message: str, facts: list[str]) -> dict:
    """No-candidates mode (OWNER-8): picks is schema-pinned to []."""
    messages = build_no_candidates_prompt(user_message, facts)
    payload = await _call(messages, 0)
    logger.info("[responder] mode=no-candidates picks=0")
    return payload
