"""Last.fm REST fallback for tag enrichment when MB has no match.

Tries `track.getTopTags` first. If null, falls back to `artist.getTopTags`.
Returns None when the API key is empty or the call errors  
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

API_BASE = "https://ws.audioscrobbler.com/2.0/"
_TOP_TAG_LIMIT = 5
# Last.fm's `count` field is a popularity weight (0-100). Filtering by a small
# floor drops noise tags without losinglegitimate genre tags.
_MIN_TAG_COUNT = 5


async def _call(client: httpx.AsyncClient, method: str, **params) -> dict | None:
    """Single GET against the Last.fm endpoint. Returns parsed JSON or None."""
    settings = get_settings()
    api_key = settings.LASTFM_API_KEY.strip()
    if not api_key:
        return None
    params.update({"method": method, "api_key": api_key, "format": "json"})
    try:
        r = await client.get(API_BASE, params=params, timeout=5.0)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        logger.debug("Last.fm %s failed: %s", method, exc)
        return None
    if "error" in data:
        return None
    return data


def _parse_tags(data: dict | None) -> list[str]:
    """Pull top tag names from a getTopTags response, count-filtered."""
    if not data:
        return []
    items = data.get("toptags", {}).get("tag", []) or []
    out: list[str] = []
    for it in items:
        try:
            count = int(it.get("count", 0) or 0)
        except (TypeError, ValueError):
            count = 0
        name = (it.get("name") or "").strip().lower()
        if name and count >= _MIN_TAG_COUNT:
            out.append(name)
        if len(out) >= _TOP_TAG_LIMIT:
            break
    return out


async def lookup_track(title: str, artist: str) -> dict[str, Any] | None:
    """Track tags first, artist tags as fallback. None if both empty / disabled."""
    if not title or not artist:
        return None
    settings = get_settings()
    if not settings.LASTFM_API_KEY.strip():
        return None
    async with httpx.AsyncClient() as client:
        data = await _call(client, "track.gettoptags", artist=artist, track=title, autocorrect=1)
        tags = _parse_tags(data)
        if not tags:
            data = await _call(client, "artist.gettoptags", artist=artist, autocorrect=1)
            tags = _parse_tags(data)
    if not tags:
        return None
    return {"title": title, "artist": artist, "tags": tags}
