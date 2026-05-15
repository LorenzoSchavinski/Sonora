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
_missing_token_warned = False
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
    global _missing_token_warned
    token = get_settings().DISCOGS_TOKEN.strip()
    if token:
        return token
    if not _missing_token_warned:
        logger.warning("Discogs lookup disabled: DISCOGS_TOKEN is not set")
        _missing_token_warned = True
    return None


async def _get_json(
    client: httpx.AsyncClient,
    path: str,
    token: str,
    *,
    params: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    await asyncio.sleep(_THROTTLE_SECONDS)
    query = dict(params or {})
    query["token"] = token
    try:
        response = await client.get(f"{API_BASE}{path}", params=query, timeout=_TIMEOUT)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        logger.warning("Discogs API request failed for %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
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
    if not title or not artist:
        return None
    token = _token()
    if token is None:
        return None

    headers = {"User-Agent": "Sonora/0.1"}
    async with httpx.AsyncClient(headers=headers) as client:
        search = await _get_json(
            client,
            "/database/search",
            token,
            params={"type": "release", "q": f"{artist} {title}", "per_page": 1},
        )
        release_id = _first_release_id(search)
        if release_id is None:
            logger.debug("Discogs missed track: %s - %s", artist, title)
            return None
        release = await _get_json(client, f"/releases/{release_id}", token)
    return _pick(release) if release else None
