from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

API_BASE = "https://api.discogs.com"
_TIMEOUT = 10.0
_THROTTLE_SECONDS = 1.0

_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT, headers={"User-Agent": "Sonora/0.1"})
    return _client
_INSTRUMENT_WORDS = {
    "bass",
    "drums",
    "guitar",
    "keyboards",
    "piano",
    "saxophone",
    "synthesizer",
    "violin",
    "vocals",
}


def is_enabled() -> bool:
    return bool(get_settings().DISCOGS_TOKEN.strip())


def _token() -> str | None:
    return get_settings().DISCOGS_TOKEN.strip() or None


async def _get_json(
    path: str,
    token: str,
    *,
    params: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    await asyncio.sleep(_THROTTLE_SECONDS)
    query = dict(params or {})
    query["token"] = token
    try:
        response = await _get_client().get(f"{API_BASE}{path}", params=query)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        # log endpoint not full URL: query carries the discogs token
        print(f"[discogs-lookup] http error for {path}: {type(exc).__name__}: {exc}", flush=True)
        logger.warning("Discogs API request failed for %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        print(f"[discogs-lookup] api error for {path}: invalid payload type {type(data).__name__}", flush=True)
        logger.warning("Discogs API returned an invalid payload for %s", path)
        return None
    return data


def _first_release_id(data: dict[str, Any] | None) -> int | None:
    results = (data or {}).get("results") or []
    if not results:
        return None
    first = results[0]
    if not isinstance(first, dict):
        return None
    release_id = first.get("id")
    return release_id if isinstance(release_id, int) else None


def _names(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items:
        name = item.strip() if isinstance(item, str) else ""
        if name:
            out.append(name)
    return out


def _label(release: dict[str, Any]) -> str | None:
    labels = release.get("labels") or []
    if not isinstance(labels, list) or not labels or not isinstance(labels[0], dict):
        return None
    name = (labels[0].get("name") or "").strip()
    return name or None


def _instruments(release: dict[str, Any]) -> list[str]:
    instruments: set[str] = set()
    for credit in release.get("extraartists") or []:
        if not isinstance(credit, dict):
            continue
        role = (credit.get("role") or "").strip()
        if role and any(word in role.casefold() for word in _INSTRUMENT_WORDS):
            instruments.add(role)
    return sorted(instruments)


def _pick(release: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "genres": _names(release.get("genres")),
        "tags": _names(release.get("styles")),
    }
    instruments = _instruments(release)
    if instruments:
        out["instruments"] = instruments
    label = _label(release)
    if label:
        out["label"] = label
    release_date = release.get("released") or release.get("year")
    if release_date:
        out["release_date"] = str(release_date)
    return out


async def lookup_track(title: str, artist: str) -> dict[str, Any] | None:
    label_artist = artist or "?"
    label_title = title or "?"
    result = await _lookup_track_inner(title, artist)
    n_genres = len((result or {}).get("genres") or [])
    n_tags = len((result or {}).get("tags") or [])
    if result is None or (n_genres == 0 and n_tags == 0):
        print(f"[discogs-lookup] miss: {label_artist} — {label_title}", flush=True)
    else:
        print(
            f"[discogs-lookup] hit: {label_artist} — {label_title} (genres={n_genres}, styles={n_tags})",
            flush=True,
        )
    return result


async def _lookup_track_inner(title: str, artist: str) -> dict[str, Any] | None:
    if not title or not artist:
        return None
    token = _token()
    if token is None:
        return None

    search = await _get_json(
        "/database/search",
        token,
        params={"type": "release", "q": f"{artist} {title}", "per_page": 1},
    )
    release_id = _first_release_id(search)
    if release_id is None:
        logger.debug("Discogs missed track: %s - %s", artist, title)
        return None
    release = await _get_json(f"/releases/{release_id}", token)
    return _pick(release) if release else None
