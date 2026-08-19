from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.catalog.text_normalize import loose_equal, normalize_dedup_key, opposite_scripts

logger = logging.getLogger(__name__)

API_BASE = "https://api.deezer.com"
_TIMEOUT = 8.0
_THROTTLE_SECONDS = 0.2
# Artist-search results weighed against each other before one is picked
# (see _resolve_artist_id). Deep enough to reach past the decoy accounts that
# crowd the head of a common-name search; that the winner bears the queried name
# at all is the name check's job, not this bound's.
_SEARCH_CANDIDATES = 5

_client: httpx.AsyncClient | None = None
_quota_hit = False


class DeezerUnavailable(Exception):
    """Deezer never answered: a transport failure, an API error payload, or the
    quota.

    Strictly distinct from a search that ran and matched nothing. Only
    `_resolve_artist_id` and `artist_top_tracks` raise it — the more_by
    discography fallback turns their emptiness into a claim about the artist's
    catalog. Enrichment (`lookup_track`) and the hint path (`related_artists`)
    stay best-effort and keep degrading to None / []. Same split as
    MusicBrainzUnavailable in mb_lookup.
    """


class DeezerIdentityUnconfirmed(Exception):
    """`/search/artist` answered with results, and none of them bears the name
    we asked for.

    A third outcome, distinct from both of the others. Deezer was reached, so
    this is not DeezerUnavailable; and it never reported an artist it holds
    nothing for, so it is not an empty answer either. The search is fuzzy: for
    an obscure name every result can be a famous near-match, and all that
    establishes is that we could not identify the artist — never that their
    catalog is empty.

    Raised rather than folded into None because the more_by discography fallback
    turns an empty listing into "this catalog holds nothing for that artist".
    Behind an unconfirmed identity that claim is about somebody else, so the
    fallback skips the source instead of counting it as one that answered
    (services/artist_discography.py).
    """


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


async def _require_json(
    path: str,
    *,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`_get_json` for the paths that may not confuse the two. Same request,
    opposite contract: the None `_get_json` folds every failure into raises here
    instead of reading downstream as an answer of "nothing"."""
    data = await _get_json(path, params=params)
    if data is None:
        raise DeezerUnavailable(f"deezer {path} did not answer")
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


def _text_name(candidate: dict[str, Any]) -> str:
    """A search result's name for a log line, never empty so a rejection list
    still shows how many results there were."""
    name = candidate.get("name")
    return name.strip() if isinstance(name, str) and name.strip() else "?"


def _names_the_artist(candidate: dict[str, Any], artist: str) -> bool:
    """Whether a search result is the artist we asked for, by name.

    §0 identity: the dedup key first, then the romanizing loose key only once
    `opposite_scripts` proves the pair is a native-vs-Latin spelling of one name
    (text_normalize) — the same script-gated rule every other comparison in the
    codebase uses, so nothing here is tuned to a particular language.
    """
    name = candidate.get("name")
    if not isinstance(name, str) or not name.strip():
        return False
    if normalize_dedup_key(name) == normalize_dedup_key(artist):
        return True
    return opposite_scripts(name, artist) and loose_equal(name, artist)


async def _resolve_artist_id(artist: str) -> int | None:
    """The Deezer artist id for `artist`: the most-followed search result that
    actually bears the name.

    Three outcomes, because the callers owe the listener three different things.
    None when the search ran and returned nothing at all — Deezer looked and has
    no such artist. DeezerUnavailable when the search never ran. And
    DeezerIdentityUnconfirmed when it returned results none of which bear the
    name: the search happened, but it settled nothing about this artist.

    Two independent tests decide the winner, and both are needed. `/search/artist`
    is not ordered by popularity: for common names the first result is routinely
    a near-zero-follower tribute or decoy account while the real artist sits a
    few slots down with orders of magnitude more fans (found by the
    discography-fallback pilot, on names as ordinary as "Drake"), so `nb_fan` is
    what tells those apart. But the search is also fuzzy, and for an obscure
    artist every result can be a famous near-match — there `nb_fan` alone picks a
    stranger and attributes a whole "more by X" turn to them, so a result that
    does not name the artist is not a candidate at all. Genuinely same-named
    artists still fall to the follower count, which remains the only signal the
    endpoint offers for them; that pick is logged, because it is the one place a
    wrong attribution can still happen silently.
    """
    search = await _require_json(
        "/search/artist", params={"q": artist, "limit": _SEARCH_CANDIDATES}
    )
    results = [item for item in search.get("data") or [] if isinstance(item, dict)]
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
        return None
    if len(candidates) > 1:
        logger.info(
            "Deezer returned %d artists named %r; taking the most followed of %s",
            len(candidates),
            artist,
            ", ".join(
                f"{_text_name(item)}({item.get('nb_fan') or 0})" for item in candidates
            ),
        )
    best = max(candidates, key=lambda item: item.get("nb_fan") or 0)
    winner_id = _deezer_id(best.get("id"))
    if winner_id is None:
        # A named winner with no usable id degrades this lookup to None just
        # like a genuine "no such artist", so the two are indistinguishable to
        # the caller without this line.
        logger.debug(
            "Deezer named winner %r for %r has no usable id: %r",
            _text_name(best), artist, best.get("id"),
        )
    return winner_id


async def related_artists(artist: str, limit: int = 10) -> list[str]:
    """Deezer's related-artist names for `artist`. Empty on miss or failure.

    Hints are low-trust context that never becomes a claim about the music
    (§6.2), so both resolution failures the discography fallback has to see — the
    outage and the unconfirmed identity — are absorbed here rather than
    propagated.
    """
    if not artist:
        return []
    try:
        artist_id = await _resolve_artist_id(artist)
    except (DeezerUnavailable, DeezerIdentityUnconfirmed) as exc:
        logger.warning("Deezer artist resolution failed for %r: %s", artist, exc)
        return []
    if artist_id is None:
        return []

    related = await _get_json(f"/artist/{artist_id}/related", params={"limit": limit})
    names: list[str] = []
    for item in (related or {}).get("data") or []:
        name = (item.get("name") or "").strip() if isinstance(item, dict) else ""
        if name:
            names.append(name)
    return names[:limit]


async def artist_top_tracks(artist: str, limit: int) -> list[tuple[str, str]]:
    """The artist's most-played tracks as (credit, title) pairs. Empty on an
    artist Deezer does not hold; raises DeezerUnavailable when Deezer never
    answered, and DeezerIdentityUnconfirmed when its search answered about
    nobody we could identify as this artist — the more_by discography fallback
    reports an empty window as a fact about the artist's catalog (§12), and
    neither of those two is one.

    Ordered by play count — the only order the endpoint has. Callers turning
    this into recommendations must not let that order through (see
    services/artist_discography.py).
    """
    if not artist or limit <= 0:
        return []
    artist_id = await _resolve_artist_id(artist)
    if artist_id is None:
        return []

    top = await _require_json(f"/artist/{artist_id}/top", params={"limit": limit})
    pairs: list[tuple[str, str]] = []
    for item in top.get("data") or []:
        if not isinstance(item, dict):
            continue
        credit_of = item.get("artist")
        credit = (credit_of.get("name") or "").strip() if isinstance(credit_of, dict) else ""
        title = (item.get("title") or "").strip()
        if credit and title:
            pairs.append((credit, title))
    return pairs
