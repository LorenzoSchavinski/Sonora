"""Seed canonicalization: MB resolution with Last.fm gap-fill (spec §5.1–§5.3).

Phase 1 (`resolve_one_*`) is per-reference MB canonicalization plus the tag
gap-fill that decides resolution itself (§5.1 "no MB/Last.fm hit" =
unresolved); the builder runs these in parallel under its own deadline.
Phase 2 (`gap_fill_lastfm`) is the budget-bounded network fan-out for §5.2
track tags and §5.1 bios — best-effort, run parallel to the hint fan-out.

Lookups degrade to bare-name unresolved entries — a raising resolver is an
infrastructure failure, noted in `degraded`, never a 500 (§6.2).
"""
import asyncio
import logging

from app.catalog.lastfm_lookup import artist_bio, artist_top_tags, track_top_tags
from app.catalog.mb_lookup import resolve_artist, resolve_recording

from app.services.constraints.hints import HINT_BUDGET_S
from app.services.constraints.model import ResolvedArtist, ResolvedSong

logger = logging.getLogger(__name__)


async def _lastfm_tags(name: str, degraded: list[str]) -> list[str]:
    try:
        return list(await artist_top_tags(name))
    except Exception as exc:  # contract says [] on failure; degrade if it leaks
        logger.warning("lastfm artist_top_tags failed for %r: %s", name, exc)
        degraded.append("lastfm_unavailable")
        return []


async def resolve_one_artist(
    name: str, degraded: list[str], gap_fill: bool = True
) -> ResolvedArtist:
    """Canonicalize one artist reference. `gap_fill=False` for exclude_artists:
    they only need a canonical name for comparison, not tags."""
    try:
        row = await resolve_artist(name)
    except Exception as exc:  # contract says never raise; degrade if it does
        logger.warning("mb resolve_artist failed for %r: %s", name, exc)
        degraded.append("mb_unavailable")
        row = None

    if row is not None:
        artist = ResolvedArtist(
            query=name,
            resolved=True,
            artist_id=row.get("artist_id"),
            mbid=row.get("mbid"),
            canonical_name=row.get("name") or name,
            genres=list(row.get("genres") or []),
            tags=list(row.get("tags") or []),
            country=row.get("country_code"),
        )
        if gap_fill and not artist.genres and not artist.tags:
            artist.tags = await _lastfm_tags(artist.name, degraded)
        return artist

    if gap_fill:
        tags = await _lastfm_tags(name, degraded)
        if tags:
            return ResolvedArtist(query=name, resolved=True, canonical_name=name, tags=tags)
    return ResolvedArtist(query=name, resolved=False, canonical_name=name)


async def resolve_one_song(entry: dict, degraded: list[str]) -> ResolvedSong:
    """Resolve one {"artist": may-be-empty, "title": required} seed (§5.2).

    The MB-only tag vector; Last.fm track tags fold in during phase 2."""
    query_artist = entry.get("artist") or None
    title = entry["title"]
    try:
        row = await resolve_recording(title, query_artist)
    except Exception as exc:
        logger.warning("mb resolve_recording failed for %r: %s", title, exc)
        degraded.append("mb_unavailable")
        row = None

    if row is None:
        return ResolvedSong(query_artist=query_artist, query_title=title, resolved=False)

    song = ResolvedSong(
        query_artist=query_artist,
        query_title=title,
        resolved=True,
        mbid=row.get("mbid"),
        canonical_title=row.get("title") or title,
        artist_name=row.get("artist_name"),
        tag_vector=[*(row.get("genres") or []), *(row.get("tags") or [])],
    )
    if query_artist is None and song.artist_name:
        # §5.2: title-only resolution is disclosed so the user can correct it.
        song.interpretation_note = (
            f"assumed '{song.canonical_title}' by {song.artist_name}"
        )
    return song


async def _fill_bio(artist: ResolvedArtist) -> None:
    artist.bio = await artist_bio(artist.name)


async def _fill_track_tags(song: ResolvedSong) -> None:
    # §5.2: tag vector = MB recording tags + Last.fm track tags (deduped).
    tags = await track_top_tags(
        song.canonical_title or song.query_title,
        song.artist_name or song.query_artist,
    )
    song.tag_vector = list(dict.fromkeys([*song.tag_vector, *tags]))


async def gap_fill_lastfm(
    artists: list[ResolvedArtist],
    songs: list[ResolvedSong],
    degraded: list[str],
    budget: float = HINT_BUDGET_S,
) -> None:
    """Phase-2 Last.fm gap-fill in parallel under the fan-out budget: bios for
    resolved artists (§5.1), track tags folded into song tag vectors (§5.2).
    Best-effort — a miss or timeout leaves the MB-only state, with a
    `degraded` note per §6.2's logged-never-silent discipline.
    """
    tasks = [
        asyncio.create_task(_fill_bio(artist))
        for artist in artists
        if artist.resolved
    ]
    tasks += [
        asyncio.create_task(_fill_track_tags(song))
        for song in songs
        if song.resolved and (song.artist_name or song.query_artist)
    ]
    if not tasks:
        return
    done, pending = await asyncio.wait(tasks, timeout=budget)
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        degraded.append("lastfm_timeout")
    for task in done:
        if task.exception() is not None:
            logger.warning("lastfm gap-fill failed: %s", task.exception())
            degraded.append("lastfm_unavailable")
