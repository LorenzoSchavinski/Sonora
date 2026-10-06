from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import httpx

from app.catalog.text_normalize import credit_names
from app.config import get_settings

logger = logging.getLogger(__name__)

API_BASE = "https://api.discogs.com"
_TIMEOUT = 10.0
_THROTTLE_SECONDS = 1.0
_PROFILE_MAX_CHARS = 400
# Discogs profile text carries bbcode-ish markup: entity refs ("[a=Radiohead:123]"),
# a bare-id form ("[a123456]"), link wrappers ("[url=...]text[/url]"), style tags.
_MARKUP_URL_RE = re.compile(r"\[url=[^\]]*\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
_MARKUP_REF_RE = re.compile(r"\[[a-z]=([^\]]*)\]", re.IGNORECASE)
_MARKUP_TAG_RE = re.compile(r"\[/?[a-z]+\]", re.IGNORECASE)
# A ref with no name leaves nothing to show, so its quotes go with it.
_ID_ONLY_REF = r"\[[a-z](?:=[\s\d:]*|\d+)\]"
_ID_ONLY_REF_RE = re.compile(
    rf"\s*(?:\"{_ID_ONLY_REF}\"|“{_ID_ONLY_REF}”|'{_ID_ONLY_REF}'"
    rf"|\({_ID_ONLY_REF}\)|{_ID_ONLY_REF})",
    re.IGNORECASE,
)


def _clean_ref(match: re.Match[str]) -> str:
    return match.group(1).split(":", 1)[0].strip()

_client: httpx.AsyncClient | None = None
_throttle_lock = asyncio.Lock()
_next_request_at = 0.0


class DiscogsUnavailable(Exception):
    """Discogs did not provide a usable response."""


class DiscogsTransportError(DiscogsUnavailable):
    """Discogs could not complete the request."""


class DiscogsMalformedPayload(DiscogsUnavailable):
    """Discogs answered, but its payload violated the endpoint contract."""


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
    global _next_request_at
    query = dict(params or {})
    query["token"] = token
    # The lock paces requests 1/s; holding it across the call would serialize
    # every concurrent lookup into its own timeout.
    async with _throttle_lock:
        loop = asyncio.get_running_loop()
        delay = max(0.0, _next_request_at - loop.time())
        if delay:
            await asyncio.sleep(delay)
        _next_request_at = loop.time() + _THROTTLE_SECONDS

    try:
        response = await _get_client().get(f"{API_BASE}{path}", params=query)
        response.raise_for_status()
    except Exception as exc:
        # log the failure class + status, never the URL: the query carries the discogs token
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logger.warning(
            "Discogs API request failed for %s: %s (status=%s)",
            path,
            type(exc).__name__,
            status,
        )
        raise DiscogsTransportError(f"discogs {path} did not answer") from exc
    try:
        data = response.json()
    except Exception as exc:
        logger.warning("Discogs API returned invalid JSON for %s", path)
        raise DiscogsMalformedPayload(f"discogs {path} answered unreadably") from exc
    if not isinstance(data, dict):
        logger.warning(
            "Discogs API returned an invalid payload for %s (%s)",
            path,
            type(data).__name__,
        )
        raise DiscogsMalformedPayload(f"discogs {path} answered unreadably")
    return data


def _first_release_id(data: dict[str, Any] | None) -> int | None:
    if data is None:
        raise DiscogsTransportError("discogs search did not answer")
    if not isinstance(data, dict):
        raise DiscogsMalformedPayload("discogs search was not an object")
    if "results" not in data or not isinstance(data["results"], list):
        raise DiscogsMalformedPayload("discogs search results was not a list")
    results = data["results"]
    if not results:
        return None
    if any(not isinstance(item, dict) for item in results):
        raise DiscogsMalformedPayload("discogs search results contained a non-object")
    first = results[0]
    release_id = first.get("id")
    if not isinstance(release_id, int) or isinstance(release_id, bool) or release_id <= 0:
        raise DiscogsMalformedPayload("discogs release id was invalid")
    return release_id


def _names(items: Any) -> list[str]:
    if items is None:
        return []
    if not isinstance(items, list):
        raise DiscogsMalformedPayload("discogs names was not a list")
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise DiscogsMalformedPayload("discogs names contained a non-string")
        name = item.strip()
        if name:
            out.append(name)
    return out


def _instruments(release: dict[str, Any]) -> list[str]:
    instruments: set[str] = set()
    credits = release.get("extraartists")
    if credits is None:
        return []
    if not isinstance(credits, list) or any(not isinstance(credit, dict) for credit in credits):
        raise DiscogsMalformedPayload("discogs extraartists was malformed")
    for credit in credits:
        role_value = credit.get("role")
        if role_value is not None and not isinstance(role_value, str):
            raise DiscogsMalformedPayload("discogs artist role was not text")
        role = (role_value or "").strip()
        if role and any(word in role.casefold() for word in _INSTRUMENT_WORDS):
            instruments.add(role)
    return sorted(instruments)


def _pick(release: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(release, dict):
        raise DiscogsMalformedPayload("discogs release was not an object")
    out: dict[str, Any] = {
        "genres": _names(release.get("genres")),
        "tags": _names(release.get("styles")),
    }
    instruments = _instruments(release)
    if instruments:
        out["instruments"] = instruments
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
        logger.debug("Discogs missed track: %s - %s", label_artist, label_title)
    else:
        logger.debug(
            "Discogs hit track: %s - %s (genres=%d, styles=%d)",
            label_artist,
            label_title,
            n_genres,
            n_tags,
        )
    return result


async def _lookup_track_inner(title: str, artist: str) -> dict[str, Any] | None:
    if not title or not artist:
        return None
    token = _token()
    if token is None:
        return None

    release_id = None
    # Whole credit, then the lead: every search is a 1 req/s paced call.
    for name in credit_names(artist)[:2]:
        search = await _get_json(
            "/database/search",
            token,
            params={"type": "release", "q": f"{name} {title}", "per_page": 1},
        )
        release_id = _first_release_id(search)
        if release_id is not None:
            break
    if release_id is None:
        logger.debug("Discogs missed track: %s - %s", artist, title)
        return None
    release = await _get_json(f"/releases/{release_id}", token)
    if release is None:
        raise DiscogsTransportError("discogs release did not answer")
    if not release:
        return None
    return _pick(release)


def _first_artist_id(data: dict[str, Any] | None) -> int | None:
    if data is None:
        raise DiscogsTransportError("discogs search did not answer")
    if not isinstance(data, dict):
        raise DiscogsMalformedPayload("discogs search was not an object")
    if "results" not in data or not isinstance(data["results"], list):
        raise DiscogsMalformedPayload("discogs search results was not a list")
    results = data["results"]
    if not results:
        return None
    if any(not isinstance(item, dict) for item in results):
        raise DiscogsMalformedPayload("discogs search results contained a non-object")
    first = results[0]
    artist_id = first.get("id")
    if not isinstance(artist_id, int) or isinstance(artist_id, bool) or artist_id <= 0:
        raise DiscogsMalformedPayload("discogs artist id was invalid")
    return artist_id


def _strip_markup(text: str) -> str:
    """Bbcode-ish cleanup of Discogs `profile` text: links and entity refs keep their
    display text, id-only refs and style tags are dropped."""
    text = _MARKUP_URL_RE.sub(r"\1", text)
    text = _ID_ONLY_REF_RE.sub("", text)
    text = _MARKUP_REF_RE.sub(_clean_ref, text)
    text = _MARKUP_TAG_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _profile(artist: dict[str, Any]) -> str | None:
    if not isinstance(artist, dict):
        raise DiscogsMalformedPayload("discogs artist was not an object")
    profile = artist.get("profile")
    if profile is None:
        return None
    if not isinstance(profile, str):
        raise DiscogsMalformedPayload("discogs artist profile was not text")
    text = _strip_markup(profile)
    if not text:
        return None
    if len(text) <= _PROFILE_MAX_CHARS:
        return text
    return text[:_PROFILE_MAX_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def _member_names(members: Any) -> list[str]:
    if members is None:
        return []
    if not isinstance(members, list) or any(not isinstance(member, dict) for member in members):
        raise DiscogsMalformedPayload("discogs members was malformed")
    out: list[str] = []
    for member in members:
        name_value = member.get("name")
        if name_value is not None and not isinstance(name_value, str):
            raise DiscogsMalformedPayload("discogs member name was not text")
        name = (name_value or "").strip()
        if name:
            out.append(name)
    return out


async def artist_info(name: str) -> dict[str, Any] | None:
    """Artist bio (`profile`) plus group `members`, None when Discogs has neither;
    a group with no profile still returns its lineup."""
    label_artist = name or "?"
    try:
        result = await _artist_info_inner(name)
    except DiscogsUnavailable as exc:
        logger.warning("Discogs artist lookup failed for %r: %s", name, exc)
        result = None
    if result is None:
        logger.debug("Discogs missed artist: %s", label_artist)
    else:
        n_members = len(result.get("members") or [])
        logger.debug(
            "Discogs hit artist: %s (profile=%s, members=%d)",
            label_artist,
            bool(result.get("profile")),
            n_members,
        )
    return result


async def _artist_info_inner(name: str) -> dict[str, Any] | None:
    if not name:
        return None
    token = _token()
    if token is None:
        return None

    search = await _get_json(
        "/database/search",
        token,
        params={"type": "artist", "q": name, "per_page": 1},
    )
    artist_id = _first_artist_id(search)
    if artist_id is None:
        logger.debug("Discogs missed artist: %s", name)
        return None
    artist = await _get_json(f"/artists/{artist_id}", token)
    if not artist:
        return None
    profile = _profile(artist)
    members = _member_names(artist.get("members"))
    if not profile and not members:
        return None
    return {"profile": profile, "members": members}
