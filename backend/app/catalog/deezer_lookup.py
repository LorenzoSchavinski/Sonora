from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.catalog.text_normalize import (
    canonical_title,
    credit_names,
    loose_equal,
    normalize_dedup_key,
    opposite_scripts,
)

logger = logging.getLogger(__name__)

API_BASE = "https://api.deezer.com"
_TIMEOUT = 8.0
_THROTTLE_SECONDS = 0.2
# Search results examined per query. Deep enough to reach past the decoys
# crowding a common-name search.
_SEARCH_CANDIDATES = 5

_client: httpx.AsyncClient | None = None
_quota_hit = False
_throttle_lock = asyncio.Lock()
_next_request_at = 0.0


class DeezerUnavailable(Exception):
    """Deezer never answered: transport failure, API error payload, or quota, as
    distinct from a search that ran and matched nothing."""


class DeezerTransportError(DeezerUnavailable):
    """Deezer could not complete the request."""


class DeezerMalformedPayload(DeezerUnavailable):
    """Deezer answered, but its payload violated the endpoint contract."""


class DeezerIdentityUnconfirmed(Exception):
    """`/search/artist` answered and no result bears the name we asked for — a third
    outcome, so callers skip the source instead of claiming an empty catalog."""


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
    global _next_request_at
    # The lock spaces request starts; holding it across the call would serialize
    # every concurrent lookup into its own timeout.
    async with _throttle_lock:
        loop = asyncio.get_running_loop()
        delay = max(0.0, _next_request_at - loop.time())
        if delay:
            await asyncio.sleep(delay)
        _next_request_at = loop.time() + _THROTTLE_SECONDS
    try:
        response = await _get_client().get(f"{API_BASE}{path}", params=params)
        response.raise_for_status()
    except Exception as exc:
        logger.warning("Deezer API request failed for %s: %s: %s", path, type(exc).__name__, exc)
        raise DeezerTransportError(f"deezer {path} did not answer") from exc
    try:
        data = response.json()
    except Exception as exc:
        logger.warning("Deezer API returned invalid JSON for %s", path)
        raise DeezerMalformedPayload(f"deezer {path} answered unreadably") from exc
    if not isinstance(data, dict):
        logger.warning("Deezer API returned a %s for %s, not an object", type(data).__name__, path)
        raise DeezerMalformedPayload(f"deezer {path} answered unreadably")
    error_payload = data.get("error")
    if "error" in data and error_payload is not None:
        if not isinstance(error_payload, dict):
            raise DeezerMalformedPayload(f"deezer {path} returned a malformed error")
        if error_payload.get("code") == 4:
            global _quota_hit
            if not _quota_hit:
                logger.info(
                    "quota exceeded (code 4) for %s — suppressing further quota warnings this session",
                    path,
                )
                _quota_hit = True
        logger.warning("api error for %s: %s", path, error_payload)
        raise DeezerTransportError(f"deezer {path} returned an API error")
    return data


async def _require_json(
    path: str,
    *,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`_get_json` for the paths that may not confuse a miss with a failure: what it
    folds into None raises here instead."""
    data = await _get_json(path, params=params)
    if data is None:
        raise DeezerTransportError(f"deezer {path} did not answer")
    if not isinstance(data, dict):
        raise DeezerMalformedPayload(f"deezer {path} answered unreadably")
    return data


def _search_results(data: dict[str, Any] | None) -> list[dict[str, Any]]:
    if data is None:
        raise DeezerTransportError("deezer search did not answer")
    if not isinstance(data, dict):
        raise DeezerMalformedPayload("deezer search was not an object")
    if "data" not in data:
        raise DeezerMalformedPayload("deezer search omitted data")
    items = data["data"]
    if not isinstance(items, list):
        raise DeezerMalformedPayload("deezer search data was not a list")
    if any(not isinstance(item, dict) for item in items):
        raise DeezerMalformedPayload("deezer search data contained a non-object")
    return items


def _is_track(item: dict[str, Any], names: list[str], query_title: str) -> bool:
    """Whether a free-text search row is the track asked for: credited to one of
    the credit's names, with a title matching the way `_names_the_artist` matches."""
    credit = item.get("artist")
    if not isinstance(credit, dict) or not any(_names_the_artist(credit, n) for n in names):
        return False
    titles = (item.get("title"), item.get("title_short"))
    return any(
        normalize_dedup_key(canonical_title(t)) == normalize_dedup_key(query_title)
        or (opposite_scripts(t, query_title) and loose_equal(canonical_title(t), query_title))
        for t in titles
        if isinstance(t, str)
    )


def _deezer_id(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _fan_count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _album_id(track: dict[str, Any]) -> int | None:
    if "album" not in track or track["album"] is None:
        return None
    album = track["album"]
    if not isinstance(album, dict):
        raise DeezerMalformedPayload("deezer track album was not an object")
    if "id" not in album or album["id"] is None:
        return None
    album_id = _deezer_id(album["id"])
    if album_id is None:
        raise DeezerMalformedPayload("deezer track album id was invalid")
    return album_id


def _genres(album: dict[str, Any] | None) -> list[str]:
    if album is None:
        return []
    if not isinstance(album, dict):
        raise DeezerMalformedPayload("deezer album was not an object")
    genre_data = album.get("genres")
    if genre_data is None:
        return []
    if not isinstance(genre_data, dict):
        raise DeezerMalformedPayload("deezer album genres was not an object")
    data = genre_data.get("data")
    if data is None:
        return []
    if not isinstance(data, list):
        raise DeezerMalformedPayload("deezer album genre data was not a list")
    if any(not isinstance(item, dict) for item in data):
        raise DeezerMalformedPayload("deezer album genres contained a non-object")
    items = data
    genres: list[str] = []
    for item in items:
        name_value = item.get("name")
        if name_value is not None and not isinstance(name_value, str):
            raise DeezerMalformedPayload("deezer album genre name was invalid")
        name = (name_value or "").strip()
        if name:
            genres.append(name)
    return genres


def _pick(track: dict[str, Any], genres: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"genres": genres}
    for source, target in [
        ("bpm", "bpm"),
        ("release_date", "release_date"),
        ("preview", "preview_url"),
    ]:
        value = track.get(source)
        if value:
            out[target] = value
    return out


async def _lookup_via_album_id(album_id: str) -> dict[str, Any] | None:
    """Fast path used when the caller already knows the deezer album id."""
    album = await _require_json(f"/album/{album_id}")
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
        logger.debug("miss: %s — %s", label_artist, label_title)
    else:
        logger.debug("hit: %s — %s (genres=%d)", label_artist, label_title, n_genres)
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

    # Free text: Deezer's fielded `artist:"" track:""` syntax answers empty for
    # tracks a plain query ranks first, so rows are verified after the fact.
    names = credit_names(artist)
    query_title = canonical_title(title)
    track = None
    for name in names:
        search = await _require_json(
            "/search/track",
            params={"q": f"{name} {query_title}", "limit": _SEARCH_CANDIDATES},
        )
        track = next(
            (item for item in _search_results(search) if _is_track(item, names, query_title)),
            None,
        )
        if track:
            break
    if not track:
        logger.debug("Deezer missed track: %s - %s", artist, title)
        return None

    track_id = _deezer_id(track.get("id"))
    if track_id is None:
        raise DeezerMalformedPayload("deezer search track id was invalid")

    payload = await _require_json(f"/track/{track_id}")
    if "id" not in payload or _deezer_id(payload["id"]) is None:
        raise DeezerMalformedPayload("deezer track id was invalid")
    track = payload

    album = None
    album_id = _album_id(track)
    if album_id is not None:
        album = await _require_json(f"/album/{album_id}")

    return _pick(track, _genres(album))


def _text_name(candidate: dict[str, Any]) -> str:
    """A result's name for a log line, never empty so a rejection list still
    shows how many results there were."""
    name = candidate.get("name")
    return name.strip() if isinstance(name, str) and name.strip() else "?"


def _names_the_artist(candidate: dict[str, Any], artist: str) -> bool:
    """Whether a search result is the artist we asked for, by name: dedup key first,
    then the loose key only once `opposite_scripts` gates it."""
    name = candidate.get("name")
    if not isinstance(name, str) or not name.strip():
        return False
    if normalize_dedup_key(name) == normalize_dedup_key(artist):
        return True
    return opposite_scripts(name, artist) and loose_equal(name, artist)


async def _resolve_artist_id(artist: str) -> tuple[int | None, int | None]:
    """The Deezer artist id for `artist`, plus the winner's follower count. Results
    must name the artist to be candidates; among those, `nb_fan` decides."""
    search = await _require_json(
        "/search/artist", params={"q": artist, "limit": _SEARCH_CANDIDATES}
    )
    if "data" not in search or not isinstance(search["data"], list):
        raise DeezerMalformedPayload("deezer artist search data was not a list")
    results = search["data"]
    for item in results:
        if not isinstance(item, dict):
            raise DeezerMalformedPayload("deezer artist search contained a non-object")
        if "id" not in item or _deezer_id(item["id"]) is None:
            raise DeezerMalformedPayload("deezer artist search id was invalid")
        if "name" in item and not isinstance(item["name"], str):
            raise DeezerMalformedPayload("deezer artist search name was invalid")
        if "nb_fan" in item and item["nb_fan"] is not None and _fan_count(item["nb_fan"]) is None:
            raise DeezerMalformedPayload("deezer artist search fan count was invalid")
    candidates = [item for item in results if _names_the_artist(item, artist)]
    if not candidates:
        if results:
            rejected = [_text_name(item) for item in results]
            logger.info(
                "Deezer identity unconfirmed for %r: no result bears the name (%s)",
                artist,
                ", ".join(rejected),
            )
            raise DeezerIdentityUnconfirmed(
                f"deezer named no artist {artist!r}; rejected: {', '.join(rejected)}"
            )
        logger.debug("Deezer search returned no artist for: %s", artist)
        return None, None
    if len(candidates) > 1:
        logger.info(
            "Deezer returned %d artists named %r; taking the most followed of %s",
            len(candidates),
            artist,
            ", ".join(
                f"{_text_name(item)}({item.get('nb_fan') or 0})" for item in candidates
            ),
        )
    best = max(candidates, key=lambda item: _fan_count(item.get("nb_fan")) or 0)
    return best["id"], _fan_count(best.get("nb_fan"))


async def artist_fan_count(artist: str) -> int | None:
    """The follower count of the artist `artist` resolves to, None when Deezer holds
    no such artist. `_resolve_artist_id`'s typed outcomes propagate."""
    _, nb_fan = await _resolve_artist_id(artist)
    return nb_fan


async def related_artists(artist: str, limit: int = 10) -> list[str]:
    """Deezer's related-artist names for `artist`, empty on miss or failure: hints
    never become a claim, so the outage is absorbed here."""
    if not artist:
        return []
    try:
        artist_id, _nb_fan = await _resolve_artist_id(artist)
    except (DeezerUnavailable, DeezerIdentityUnconfirmed) as exc:
        logger.warning("Deezer artist resolution failed for %r: %s", artist, exc)
        return []
    if artist_id is None:
        return []

    try:
        related = await _require_json(f"/artist/{artist_id}/related", params={"limit": limit})
    except DeezerUnavailable as exc:
        logger.warning("Deezer related artists failed for %r: %s", artist, exc)
        return []
    if "data" not in related or not isinstance(related["data"], list):
        logger.warning("Deezer related artists returned malformed data for %r", artist)
        return []
    if any(not isinstance(item, dict) for item in related["data"]):
        logger.warning("Deezer related artists returned a malformed item for %r", artist)
        return []
    names: list[str] = []
    for item in related["data"]:
        name_value = item.get("name")
        if name_value is not None and not isinstance(name_value, str):
            logger.warning("Deezer related artist name was malformed for %r", artist)
            continue
        name = (name_value or "").strip()
        if name:
            names.append(name)
    return names[:limit]


async def artist_top_tracks(artist: str, limit: int) -> list[tuple[str, str]]:
    """The artist's most-played tracks as (credit, title) pairs, empty for an artist
    Deezer does not hold. Ordered by play count, the only order the endpoint has."""
    if not artist or limit <= 0:
        return []
    artist_id, _nb_fan = await _resolve_artist_id(artist)
    if artist_id is None:
        return []

    top = await _require_json(f"/artist/{artist_id}/top", params={"limit": limit})
    if "data" not in top or not isinstance(top["data"], list):
        raise DeezerMalformedPayload("deezer artist top data was not a list")
    if any(not isinstance(item, dict) for item in top["data"]):
        raise DeezerMalformedPayload("deezer artist top contained a non-object")
    pairs: list[tuple[str, str]] = []
    for item in top["data"]:
        credit_of = item.get("artist")
        if "artist" in item and credit_of is not None and not isinstance(credit_of, dict):
            raise DeezerMalformedPayload("deezer artist top credit was not an object")
        if isinstance(credit_of, dict) and "name" in credit_of and not isinstance(credit_of["name"], str):
            raise DeezerMalformedPayload("deezer artist top credit name was invalid")
        if "title" in item and not isinstance(item["title"], str):
            raise DeezerMalformedPayload("deezer artist top title was invalid")
        credit = (credit_of.get("name") or "").strip() if isinstance(credit_of, dict) else ""
        title = (item.get("title") or "").strip()
        if credit and title:
            pairs.append((credit, title))
    return pairs
