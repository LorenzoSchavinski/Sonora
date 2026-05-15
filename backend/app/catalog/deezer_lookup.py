from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

API_BASE = "https://api.deezer.com"
_TIMEOUT = 8.0
_THROTTLE_SECONDS = 0.2


async def _get_json(
    client: httpx.AsyncClient,
    path: str,
    *,
    params: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    await asyncio.sleep(_THROTTLE_SECONDS)
    try:
        response = await client.get(f"{API_BASE}{path}", params=params, timeout=_TIMEOUT)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        logger.warning("Deezer API request failed for %s: %s", path, exc)
        return None
    if not isinstance(data, dict) or data.get("error"):
        logger.warning("Deezer API returned an error for %s", path)
        return None
    return data


def _search_query(title: str, artist: str) -> str:
    return f'artist:"{artist}" track:"{title}"'


def _first_search_result(data: dict[str, Any] | None) -> dict[str, Any] | None:
    items = (data or {}).get("data") or []
    if not items:
        return None
    item = items[0]
    return item if isinstance(item, dict) else None


def _deezer_id(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _album_id(track: dict[str, Any]) -> int | None:
    album = track.get("album") or {}
    album_id = album.get("id") if isinstance(album, dict) else None
    return _deezer_id(album_id)


def _genres(album: dict[str, Any] | None) -> list[str]:
    genre_data = (album or {}).get("genres") or {}
    data = genre_data.get("data") if isinstance(genre_data, dict) else []
    items = data if isinstance(data, list) else []
    genres: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = (item.get("name") or "").strip()
        if name:
            genres.append(name)
    return genres


def _pick(track: dict[str, Any], genres: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"genres": genres}
    for source, target in [
        ("bpm", "bpm"),
        ("isrc", "isrc"),
        ("release_date", "release_date"),
        ("preview", "preview_url"),
    ]:
        value = track.get(source)
        if value:
            out[target] = value
    return out


async def lookup_track(title: str, artist: str) -> dict[str, Any] | None:
    if not title or not artist:
        return None

    async with httpx.AsyncClient() as client:
        search = await _get_json(
            client,
            "/search/track",
            params={"q": _search_query(title, artist), "limit": 1},
        )
        track = _first_search_result(search)
        if not track:
            logger.debug("Deezer missed track: %s - %s", artist, title)
            return None

        track_id = _deezer_id(track.get("id"))
        if track_id is None:
            logger.debug("Deezer search result had no usable track id: %s - %s", artist, title)
            return None

        payload = await _get_json(client, f"/track/{track_id}")
        if not payload:
            return None
        track = payload

        album = None
        album_id = _album_id(track)
        if album_id is not None:
            album = await _get_json(client, f"/album/{album_id}")

    return _pick(track, _genres(album))
