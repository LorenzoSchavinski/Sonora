"""Last.fm client, two contracts over one endpoint: `_require_call` preserves typed
failures, while `_call` / `_call_and_parse` fold the unusable into an empty answer.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any, TypeVar

import httpx

from app.catalog.text_normalize import credit_names
from app.config import get_settings

logger = logging.getLogger(__name__)

API_BASE = "https://ws.audioscrobbler.com/2.0/"
_TIMEOUT = 3.0
_TOP_TAG_LIMIT = 5
# Last.fm's `count` is a popularity weight (0-100); a small floor drops noise
# tags without losing legitimate genre tags.
_MIN_TAG_COUNT = 5
_BIO_MAX_CHARS = 400
# Every bio summary ends with a `<a href="...">Read more on Last.fm</a>` link.
_BIO_LINK_RE = re.compile(r"\s*<a\s+href=.*?</a>\.?\s*$", re.IGNORECASE | re.DOTALL)
# Last.fm reports an artist or track it does not hold as HTTP 200 with this code,
# an answer ABOUT THE MUSIC. Every other code is the request failing.
_ERROR_NOT_FOUND = 6

_client: httpx.AsyncClient | None = None

_Parsed = TypeVar("_Parsed")


class LastfmUnavailable(Exception):
    """Last.fm never answered usably: transport failure, non-2xx status, unreadable
    payload, or an API error other than "not found"."""


class LastfmTransportError(LastfmUnavailable):
    """Last.fm could not complete the request."""


class LastfmMalformedPayload(LastfmUnavailable):
    """Last.fm answered, but its payload violated the endpoint contract."""


def is_enabled() -> bool:
    """Whether Last.fm is configured at all; callers whose empty answer becomes a
    claim check it, since an integration nobody switched on is not an outage."""
    return bool(get_settings().LASTFM_API_KEY.strip())


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _client


async def _require_call(method: str, **params) -> dict:
    """Single GET, for the paths that may not confuse a miss with a failure: empty
    for `_ERROR_NOT_FOUND`, raising for anything not an answer about the music."""
    api_key = get_settings().LASTFM_API_KEY.strip()
    if not api_key:
        # Unlogged: a deployment without Last.fm would emit this per track.
        raise LastfmUnavailable(f"lastfm {method} has no api key")
    params.update({"method": method, "api_key": api_key, "format": "json"})
    try:
        r = await _get_client().get(API_BASE, params=params)
        r.raise_for_status()
    except LastfmUnavailable:
        raise
    except Exception as exc:
        # log the failure class + status, never the URL: the query string carries the api key
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logger.warning(
            "Last.fm %s failed: %s (status=%s)", method, type(exc).__name__, status
        )
        raise LastfmTransportError(f"lastfm {method} did not answer") from exc
    try:
        data = r.json()
    except Exception as exc:
        logger.warning("Last.fm %s answered with invalid JSON", method)
        raise LastfmMalformedPayload(f"lastfm {method} answered unreadably") from exc
    if not isinstance(data, dict):
        logger.warning(
            "Last.fm %s answered with a %s, not an object", method, type(data).__name__
        )
        raise LastfmMalformedPayload(f"lastfm {method} answered unreadably")
    if "error" not in data:
        return data
    error = data.get("error")
    if not isinstance(error, int) or isinstance(error, bool):
        raise LastfmMalformedPayload(f"lastfm {method} returned a malformed error")
    if error == _ERROR_NOT_FOUND:
        logger.debug("not found for %s: %s", method, data.get("message"))
        return {}
    logger.warning("api error for %s: %s %s", method, error, data.get("message"))
    raise LastfmTransportError(f"lastfm {method} returned error {error}")


async def _call(method: str, **params) -> dict | None:
    """`_require_call` for best-effort paths that read the payload themselves: an
    outage and an answer holding nothing are both None."""
    try:
        return await _require_call(method, **params)
    except LastfmUnavailable:
        return None


async def _call_and_parse(
    parse: Callable[[dict], _Parsed], method: str, **params
) -> _Parsed:
    """`_call` for the best-effort paths whose PARSING can also reject a payload;
    both halves come back as whatever the parser makes of an empty payload."""
    try:
        return parse(await _require_call(method, **params))
    except LastfmUnavailable:
        return parse({})


def _text(value: Any) -> str:
    """A stripped string, or empty for anything that is not one."""
    return value.strip() if isinstance(value, str) else ""


def _entries(data: dict, container: str, key: str) -> list[dict]:
    """The entry objects under `data[container][key]`. A missing container or key is
    an answer holding nothing; one of the WRONG TYPE is no answer at all and raises."""
    if not isinstance(data, dict):
        raise LastfmMalformedPayload("lastfm response was not an object")
    if container not in data:
        return []
    container_value = data[container]
    if not isinstance(container_value, dict):
        logger.warning("Last.fm %s was not an object: %r", container, container_value)
        raise LastfmMalformedPayload(f"lastfm {container} answered unreadably")
    if key not in container_value:
        return []
    items = container_value.get(key)
    if isinstance(items, dict):  # a lone result comes back unwrapped
        items = [items]
    if not isinstance(items, list):
        logger.warning("Last.fm %s.%s was not a list: %r", container, key, items)
        raise LastfmMalformedPayload(f"lastfm {container}.{key} answered unreadably")
    if any(not isinstance(item, dict) for item in items):
        raise LastfmMalformedPayload(f"lastfm {container}.{key} contained a non-object")
    return items


def _parse_tags(data: dict) -> list[str]:
    """Top tag names from a getTopTags response, count-filtered. The empty payload
    ("no such artist", or a folded failure) has no tags in it."""
    if not isinstance(data, dict):
        raise LastfmMalformedPayload("lastfm response was not an object")
    if not data:
        return []
    out: list[str] = []
    for item in _entries(data, "toptags", "tag"):
        if "name" not in item or not isinstance(item["name"], str):
            raise LastfmMalformedPayload("lastfm tag name was invalid")
        raw_count = item.get("count")
        if (
            "count" not in item
            or raw_count is None
            or isinstance(raw_count, bool)
            or not isinstance(raw_count, (int, str))
        ):
            raise LastfmMalformedPayload("lastfm tag count was invalid")
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            raise LastfmMalformedPayload("lastfm tag count was invalid")
        name = _text(item.get("name")).lower()
        if name and count >= _MIN_TAG_COUNT:
            out.append(name)
        if len(out) >= _TOP_TAG_LIMIT:
            break
    return out


async def lookup_track(title: str, artist: str) -> dict[str, Any] | None:
    """Track tags per credit name (whole credit, then each member); artist tags as
    fallback for the whole credit and its lead only. None if all empty / disabled."""
    label_artist = artist or "?"
    label_title = title or "?"
    if not title or not artist:
        logger.debug("miss: %s — %s", label_artist, label_title)
        return None
    if not is_enabled():
        logger.debug("miss: %s — %s", label_artist, label_title)
        return None
    names = credit_names(artist)
    for name in names:
        tags = _parse_tags(
            await _require_call("track.gettoptags", artist=name, track=title, autocorrect=1)
        )
        if not tags and name in names[:2]:
            tags = _parse_tags(
                await _require_call("artist.gettoptags", artist=name, autocorrect=1)
            )
        if tags:
            logger.debug("hit: %s — %s (tags=%d)", label_artist, label_title, len(tags))
            return {"title": title, "artist": artist, "tags": tags}
    logger.debug("miss: %s — %s", label_artist, label_title)
    return None


async def track_top_tags(title: str, artist: str) -> list[str]:
    """Top tags for a track, count-filtered and capped; raises when Last.fm never
    answered readably. Track-only: an artist-tag fallback would blur the song."""
    if not title or not artist:
        return []
    return _parse_tags(
        await _require_call("track.gettoptags", artist=artist, track=title, autocorrect=1)
    )


async def artist_top_tags(artist: str) -> list[str]:
    """Top tags for an artist, count-filtered and capped. Empty on failure."""
    if not artist:
        return []
    return await _call_and_parse(
        _parse_tags, "artist.gettoptags", artist=artist, autocorrect=1
    )


async def artist_top_tracks(artist: str, limit: int) -> list[tuple[str, str]]:
    """The artist's most-scrobbled tracks as (credit, title) pairs, in Last.fm's own
    spelling. Ordered by play count, the only order the endpoint has."""
    if not artist or limit <= 0:
        return []
    data = await _require_call(
        "artist.gettoptracks", artist=artist, autocorrect=1, limit=limit
    )
    pairs: list[tuple[str, str]] = []
    for item in _entries(data, "toptracks", "track"):
        credit_of = item.get("artist")
        if "artist" in item and credit_of is not None and not isinstance(credit_of, dict):
            raise LastfmMalformedPayload("lastfm track credit was not an object")
        if (
            isinstance(credit_of, dict)
            and "name" in credit_of
            and credit_of["name"] is not None
            and not isinstance(credit_of["name"], str)
        ):
            raise LastfmMalformedPayload("lastfm track credit name was invalid")
        if (
            "name" in item
            and item["name"] is not None
            and not isinstance(item["name"], str)
        ):
            raise LastfmMalformedPayload("lastfm track name was invalid")
        credit = _text(credit_of.get("name")) if isinstance(credit_of, dict) else ""
        title = _text(item.get("name"))
        if credit and title:
            pairs.append((credit, title))
    return pairs


async def similar_artists(artist: str, limit: int = 10) -> list[str]:
    """Last.fm's similar-artist names. Empty on failure."""
    if not artist:
        return []
    entries = await _call_and_parse(
        lambda data: _entries(data, "similarartists", "artist"),
        "artist.getsimilar",
        artist=artist,
        autocorrect=1,
        limit=limit,
    )
    names = [_text(item.get("name")) for item in entries]
    return [name for name in names if name]


async def artist_bio(artist: str) -> str | None:
    """Bio summary, link-stripped and cut to a word boundary. None when absent."""
    if not artist:
        return None
    data = await _call("artist.getinfo", artist=artist, autocorrect=1)
    if not isinstance(data, dict):
        return None
    artist_data = (data or {}).get("artist")
    if artist_data is None:
        return None
    if not isinstance(artist_data, dict):
        logger.warning("Last.fm artist bio answered with a non-object artist")
        return None
    bio = artist_data.get("bio")
    if bio is None:
        return None
    if not isinstance(bio, dict):
        logger.warning("Last.fm artist bio answered with a non-object bio")
        return None
    summary = bio.get("summary")
    if summary is None:
        return None
    if not isinstance(summary, str):
        logger.warning("Last.fm artist bio summary was not text")
        return None
    text = _BIO_LINK_RE.sub("", summary).strip()
    if not text:
        logger.debug("Last.fm bio missing for %s", artist)
        return None
    if len(text) <= _BIO_MAX_CHARS:
        return text
    return text[:_BIO_MAX_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
