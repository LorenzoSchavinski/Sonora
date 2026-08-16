from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

from app.catalog.text_normalize import track_key
from app.llm.base import LLMMessage
from app.llm.prompts.proposer_prompt import build_proposer_prompt
from app.llm.roles import get_llm_for_role
from app.services.constraints.model import ConstraintSet
from app.services.planner import PlanDecision

logger = logging.getLogger(__name__)
_RETRY_BACKOFF_SECONDS = 0.2
_MAX_CLEANED_PROPOSALS = 30
_PROPOSAL_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "proposed_tracks",
        "strict": True,
        "schema": {
            # Top-level object, not array: some OpenAI-compatible providers
            # (Groq) reject a top-level array under strict json_schema mode.
            "type": "object",
            "properties": {
                "tracks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "artist": {"type": "string"},
                            "title": {"type": "string"},
                        },
                        "required": ["artist", "title"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["tracks"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class ProposedTrack:
    artist: str
    title: str


def _parse_tracks(content: object) -> list[object] | None:
    if not isinstance(content, str):
        return None
    text = content.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:-1]).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None

    if isinstance(value, dict):
        value = value.get("tracks")
    if not isinstance(value, list):
        return None
    return value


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


def _clean_tracks(
    raw_tracks: list[object], constraints: ConstraintSet
) -> list[ProposedTrack]:
    count = min(constraints.proposer.desired_count, _MAX_CLEANED_PROPOSALS)
    if count <= 0:
        return []

    blocklist = constraints.proposer.active_blocklist
    tracks: list[ProposedTrack] = []
    for raw_track in raw_tracks:
        if not isinstance(raw_track, dict):
            continue
        artist = raw_track.get("artist")
        title = raw_track.get("title")
        if not isinstance(artist, str) or not isinstance(title, str):
            continue
        artist = artist.strip()
        title = title.strip()
        if not artist or not title:
            continue

        key = track_key(artist, title)
        if key in blocklist:
            continue
        tracks.append(ProposedTrack(artist=artist, title=title))
        if len(tracks) >= count:
            break
    return tracks


async def propose_tracks(
    plan: PlanDecision, constraints: ConstraintSet
) -> list[ProposedTrack]:
    prompt = build_proposer_prompt(plan, constraints)
    messages = [LLMMessage(role="user", content=prompt)]

    for attempt in (1, 2):
        try:
            response = await get_llm_for_role("proposer").generate(
                messages,
                temperature=0.4,
                max_tokens=4096,
                response_format=_PROPOSAL_RESPONSE_FORMAT,
            )
        except Exception as exc:
            logger.warning(
                "proposer attempt %d provider failure: %s", attempt, exc
            )
            if attempt == 1 and _has_retryable_status(exc):
                await asyncio.sleep(_RETRY_BACKOFF_SECONDS)
                continue
            return []

        raw_tracks = _parse_tracks(response.content)
        if raw_tracks is None:
            logger.warning("[proposer] response was not a parseable {\"tracks\": [...]} payload")
            return []
        cleaned = _clean_tracks(raw_tracks, constraints)
        logger.info(
            "[proposer] proposed %d track(s) (raw=%d, blocklist=%d)",
            len(cleaned), len(raw_tracks), len(constraints.proposer.active_blocklist),
        )
        return cleaned
