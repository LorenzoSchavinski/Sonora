from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

API_BASE = "https://api.deezer.com"
_TIMEOUT = 8.0
_THROTTLE_SECONDS = 0.2

_client: httpx.AsyncClient | None = None
_quota_hit = False


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers={"Accept-Language": "en-US,en;q=0.9"},
        )
    return _client


async def _get_json(
    path: str,
    *,
    params: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    await asyncio.sleep(_THROTTLE_SECONDS)
    try:
        response = await _get_client().get(f"{API_BASE}{path}", params=params)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        print(f"[deezer-lookup] http error for {path}: {type(exc).__name__}: {exc}", flush=True)
        logger.warning("Deezer API request failed for %s: %s", path, exc)
        return None
    if not isinstance(data, dict) or data.get("error"):
        error_payload = data.get("error") if isinstance(data, dict) else data
        if isinstance(error_payload, dict) and error_payload.get("code") == 4:
            global _quota_hit
            if not _quota_hit:
                print(
                    f"[deezer-lookup] quota exceeded (code 4) for {path} — suppressing further quota warnings this session",
                    flush=True,
                )
                _quota_hit = True
            return None
        print(f"[deezer-lookup] api error for {path}: {error_payload}", flush=True)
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


async def _lookup_via_album_id(album_id: str) -> dict[str, Any] | None:
    """Fast path used when the caller already knows the deezer album id."""
    album = await _get_json(f"/album/{album_id}")
    if not album:
        return None
    genres = _genres(album)
    if not genres:
        return None
    return {"genres": genres}


async def lookup_track(
    title: str,
    artist: str,
    album_id: str | None = None,
) -> dict[str, Any] | None:
    label_artist = artist or "?"
    label_title = title or "?"
    result = await _lookup_track_inner(title, artist, album_id)
    n_genres = len((result or {}).get("genres") or [])
    if result is None or n_genres == 0:
        print(f"[deezer-lookup] miss: {label_artist} — {label_title}", flush=True)
    else:
        print(
            f"[deezer-lookup] hit: {label_artist} — {label_title} (genres={n_genres})",
            flush=True,
        )
    return result


async def _lookup_track_inner(
    title: str,
    artist: str,
    album_id: str | None,
) -> dict[str, Any] | None:
    if not title or not artist:
        return None

    if album_id:
        return await _lookup_via_album_id(album_id)

    search = await _get_json(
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

    payload = await _get_json(f"/track/{track_id}")
    if not payload:
        return None
    track = payload

    album = None
    album_id = _album_id(track)
    if album_id is not None:
        album = await _get_json(f"/album/{album_id}")

    return _pick(track, _genres(album))


async def related_artists(artist: str, limit: int = 10) -> list[str]:
    """Deezer's related-artist names for `artist`. Empty on miss or failure."""
    if not artist:
        return []
    search = await _get_json("/search/artist", params={"q": artist, "limit": 1})
    artist_id = _deezer_id((_first_search_result(search) or {}).get("id"))
    if artist_id is None:
        logger.debug("Deezer missed artist: %s", artist)
        return []

    related = await _get_json(f"/artist/{artist_id}/related", params={"limit": limit})
    names: list[str] = []
    for item in (related or {}).get("data") or []:
        name = (item.get("name") or "").strip() if isinstance(item, dict) else ""
        if name:
            names.append(name)
    return names[:limit]
