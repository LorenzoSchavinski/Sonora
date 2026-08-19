"""Last.fm client.

Two contracts over one endpoint: `_require_call` classifies the outcome for the
paths whose emptiness becomes a claim about the music, `_call` /
`_call_and_parse` fold everything unusable into an empty answer for the
best-effort ones. Tag lookup tries `track.getTopTags` first and falls back to
`artist.getTopTags`.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any, TypeVar

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

API_BASE = "https://ws.audioscrobbler.com/2.0/"
_TIMEOUT = 3.0
_TOP_TAG_LIMIT = 5
# Last.fm's `count` field is a popularity weight (0-100). Filtering by a small
# floor drops noise tags without losinglegitimate genre tags.
_MIN_TAG_COUNT = 5
_BIO_MAX_CHARS = 400
# Every bio summary ends with a `<a href="...">Read more on Last.fm</a>` link.
_BIO_LINK_RE = re.compile(r"\s*<a\s+href=.*?</a>\.?\s*$", re.IGNORECASE | re.DOTALL)
# Last.fm reports an artist or track it does not hold as HTTP 200 with this code
# in the body — an answer ABOUT THE MUSIC, not a failure of the request. Every
# other code is the request failing (10 = invalid key, which also arrives as a
# 403; 29 = rate limit), as is any non-2xx status.
_ERROR_NOT_FOUND = 6

_client: httpx.AsyncClient | None = None

_Parsed = TypeVar("_Parsed")


class LastfmUnavailable(Exception):
    """Last.fm never answered usably: a transport failure, a non-2xx status, a
    payload that is not an object, a body whose shape violates the documented
    envelope, or an API error other than "not found".

    Strictly distinct from a call that ran and found nothing — an artist or
    track Last.fm does not hold comes back as `_ERROR_NOT_FOUND` on a healthy
    200, which is an answer and reads downstream as an empty one. Only the paths
    whose empty answer becomes a claim about the MUSIC raise this —
    `track_top_tags` (the §5.2 seed rescue) and `artist_top_tracks` (the more_by
    discography fallback) — because their callers turn emptiness into "we hold
    no such song / no such artist" and must not say that about a call that never
    ran. An unconfigured Last.fm raises it too, but never reaches those callers:
    they gate on `is_enabled()` first, because a source nobody switched on has
    not failed. Enrichment, artist tags and bios stay best-effort and keep
    degrading to [] / None. Same split as MusicBrainzUnavailable in mb_lookup.

    Raised from two places, for one reason: `_require_call` when the envelope
    never arrived, and `_entries` when the envelope arrived with a member of the
    wrong type. Both are payloads we cannot read an answer out of, and neither
    is evidence that Last.fm holds nothing.
    """


def is_enabled() -> bool:
    """Whether Last.fm is configured at all (same house pattern as
    discogs_lookup.is_enabled).

    The callers whose empty answer becomes a claim check this and skip the
    source entirely: an optional integration that was never switched on is not
    an outage, and reporting it as one would put a technical apology and a
    "try again" in front of a listener over a key that is never coming.
    """
    return bool(get_settings().LASTFM_API_KEY.strip())


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _client


async def _require_call(method: str, **params) -> dict:
    """Single GET against the Last.fm endpoint, for the paths that may not
    confuse a miss with a failure.

    Returns the parsed payload, empty for `_ERROR_NOT_FOUND` — Last.fm saying it
    holds no such artist or track, which the parsers below read as no tags / no
    tracks. Raises LastfmUnavailable for everything that is not an answer about
    the music: no API key, a transport failure, a non-2xx status, a payload that
    is not an object, and every other API error code.
    """
    api_key = get_settings().LASTFM_API_KEY.strip()
    if not api_key:
        # Deliberately unlogged: a deployment that never configured Last.fm
        # would emit this per track. `is_enabled` is how callers stay off this
        # path rather than absorbing it.
        raise LastfmUnavailable(f"lastfm {method} has no api key")
    params.update({"method": method, "api_key": api_key, "format": "json"})
    try:
        r = await _get_client().get(API_BASE, params=params)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        # log endpoint name not full URL: query string carries the api key
        logger.warning("Last.fm %s failed: %s", method, exc)
        raise LastfmUnavailable(f"lastfm {method} did not answer") from exc
    if not isinstance(data, dict):
        logger.warning(
            "Last.fm %s answered with a %s, not an object", method, type(data).__name__
        )
        raise LastfmUnavailable(f"lastfm {method} answered unreadably")
    if "error" not in data:
        return data
    error = data.get("error")
    if error == _ERROR_NOT_FOUND:
        print(f"[lastfm-lookup] not found for {method}: {data.get('message')}", flush=True)
        return {}
    print(f"[lastfm-lookup] api error for {method}: {error} {data.get('message')}", flush=True)
    raise LastfmUnavailable(f"lastfm {method} returned error {error}")


async def _call(method: str, **params) -> dict | None:
    """`_require_call` for the best-effort paths that read the payload
    themselves, which have no use for the distinction: an outage and an answer
    holding nothing are both None here, and whatever went wrong is already
    logged where it happened. Paths that read it through `_entries` want
    `_call_and_parse`, which folds the shape too."""
    try:
        return await _require_call(method, **params)
    except LastfmUnavailable:
        return None


async def _call_and_parse(
    parse: Callable[[dict], _Parsed], method: str, **params
) -> _Parsed:
    """`_call` for the best-effort paths whose PARSING can reject the payload
    too.

    `_entries` raises on a shape violation exactly as `_require_call` raises on
    an unreadable envelope, so folding only the call would let the shape escape
    to callers that promise to degrade quietly. Both halves come back as
    whatever the parser makes of an empty payload — [] for both parsers here —
    because nothing on these paths becomes a claim about the music.
    """
    try:
        return parse(await _require_call(method, **params))
    except LastfmUnavailable:
        return parse({})


def _text(value: Any) -> str:
    """A stripped string, or empty for anything that is not one."""
    return value.strip() if isinstance(value, str) else ""


def _entries(data: dict, container: str, key: str) -> list[dict]:
    """The entry objects under `data[container][key]`, whatever shape came back.

    Last.fm collapses a single result to a bare object, so one entry arrives
    unwrapped. A missing container or a missing key is an answer holding
    nothing — the shape is intact, there is simply no entry in it. A container
    or a value of the WRONG TYPE is not an answer at all, and is classified like
    the unreadable envelope in `_require_call`: logged and raised. Returning []
    for it put "Last.fm holds no tracks for this artist" in front of the
    listener on the strength of a body we could not read, which is the one thing
    the claim paths may never say.

    The best-effort callers never see the exception — `_call_and_parse` folds it
    back into the empty answer they expect.
    """
    container_value = data.get(container)
    if container_value is None:
        return []
    if not isinstance(container_value, dict):
        logger.warning("Last.fm %s was not an object: %r", container, container_value)
        raise LastfmUnavailable(f"lastfm {container} answered unreadably")
    items = container_value.get(key)
    if items is None:
        return []
    if isinstance(items, dict):  # a lone result comes back unwrapped
        items = [items]
    if not isinstance(items, list):
        logger.warning("Last.fm %s.%s was not a list: %r", container, key, items)
        raise LastfmUnavailable(f"lastfm {container}.{key} answered unreadably")
    return [item for item in items if isinstance(item, dict)]


def _parse_tags(data: dict) -> list[str]:
    """Pull top tag names from a getTopTags response, count-filtered. The empty
    payload — what `_require_call` returns for "no such artist / track", and what
    `_call_and_parse` folds a failure into — has no tags in it."""
    if not data:
        return []
    out: list[str] = []
    for item in _entries(data, "toptags", "tag"):
        try:
            count = int(item.get("count", 0) or 0)
        except (TypeError, ValueError):
            count = 0
        name = _text(item.get("name")).lower()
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
    if not is_enabled():
        print(f"[lastfm-lookup] miss: {label_artist} — {label_title}", flush=True)
        return None
    tags = await _call_and_parse(
        _parse_tags, "track.gettoptags", artist=artist, track=title, autocorrect=1
    )
    if not tags:
        tags = await _call_and_parse(
            _parse_tags, "artist.gettoptags", artist=artist, autocorrect=1
        )
    if not tags:
        print(f"[lastfm-lookup] miss: {label_artist} — {label_title}", flush=True)
        return None
    print(
        f"[lastfm-lookup] hit: {label_artist} — {label_title} (tags={len(tags)})",
        flush=True,
    )
    return {"title": title, "artist": artist, "tags": tags}


async def track_top_tags(title: str, artist: str) -> list[str]:
    """Top tags for a track, count-filtered and capped. Empty when Last.fm
    answered and holds no tags for it — including its "no such track" answer
    (`_ERROR_NOT_FOUND`); raises LastfmUnavailable when Last.fm never answered
    readably, because the §5.2 seed rescue reads emptiness as "no such recording
    anywhere".

    Callers gate on `is_enabled()`: an unconfigured Last.fm raises here like any
    other non-answer, and a source nobody switched on must not reach the
    listener as an outage.

    Track-only by design (spec §5.2): the caller combines these with MB
    recording tags, so an artist-tag fallback here would blur the song.
    """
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
    """The artist's most-scrobbled tracks as (credit, title) pairs. Empty when
    Last.fm answered and holds nothing for the name — including its "no such
    artist" answer (`_ERROR_NOT_FOUND`); raises LastfmUnavailable when Last.fm
    never answered readably, because the more_by discography fallback reports an
    empty window as a fact about the artist's catalog (§12).

    Callers gate on `is_enabled()`: an unconfigured Last.fm raises here like any
    other non-answer, and a source nobody switched on must not reach the
    listener as an outage.

    The credit is Last.fm's own spelling rather than the queried one: it is what
    the catalog verifier will search with downstream, and `autocorrect` means
    the two need not agree.

    Ordered by play count, because that is the only order the endpoint has.
    Callers turning this into recommendations must not let that order through
    (see services/artist_discography.py).
    """
    if not artist or limit <= 0:
        return []
    data = await _require_call(
        "artist.gettoptracks", artist=artist, autocorrect=1, limit=limit
    )
    pairs: list[tuple[str, str]] = []
    for item in _entries(data, "toptracks", "track"):
        credit_of = item.get("artist")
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
    bio = ((data or {}).get("artist") or {}).get("bio") or {}
    text = _BIO_LINK_RE.sub("", bio.get("summary") or "").strip()
    if not text:
        logger.debug("Last.fm bio missing for %s", artist)
        return None
    if len(text) <= _BIO_MAX_CHARS:
        return text
    return text[:_BIO_MAX_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
