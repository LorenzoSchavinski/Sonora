"""Tries `track.getTopTags` first. If null, falls back to `artist.getTopTags`. 
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

API_BASE = "https://ws.audioscrobbler.com/2.0/"
_TIMEOUT = 3.0
_TOP_TAG_LIMIT = 5
# Last.fm's `count` field is a popularity weight (0-100). Filtering by a small
# floor drops noise tags without losinglegitimate genre tags.
_MIN_TAG_COUNT = 5

_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _client


async def _call(method: str, **params) -> dict | None:
    """Single GET against the Last.fm endpoint. Returns parsed JSON or None."""
    settings = get_settings()
    api_key = settings.LASTFM_API_KEY.strip()
    if not api_key:
        return None
    params.update({"method": method, "api_key": api_key, "format": "json"})
    try:
        r = await _get_client().get(API_BASE, params=params)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        # log endpoint name not full URL: query string carries the api key
        print(f"[lastfm-lookup] http error for {method}: {type(exc).__name__}: {exc}", flush=True)
        logger.debug("Last.fm %s failed: %s", method, exc)
        return None
    if "error" in data:
        print(f"[lastfm-lookup] api error for {method}: {data.get('error')} {data.get('message')}", flush=True)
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
    label_artist = artist or "?"
    label_title = title or "?"
    if not title or not artist:
        print(f"[lastfm-lookup] miss: {label_artist} — {label_title}", flush=True)
        return None
    settings = get_settings()
    if not settings.LASTFM_API_KEY.strip():
        print(f"[lastfm-lookup] miss: {label_artist} — {label_title}", flush=True)
        return None
    data = await _call("track.gettoptags", artist=artist, track=title, autocorrect=1)
    tags = _parse_tags(data)
    if not tags:
        data = await _call("artist.gettoptags", artist=artist, autocorrect=1)
        tags = _parse_tags(data)
    if not tags:
        print(f"[lastfm-lookup] miss: {label_artist} — {label_title}", flush=True)
        return None
    print(
        f"[lastfm-lookup] hit: {label_artist} — {label_title} (tags={len(tags)})",
        flush=True,
    )
    return {"title": title, "artist": artist, "tags": tags}
