"""Seed canonicalization: MB resolution with Last.fm and Discogs gap-fill.

Phase 1 (`resolve_one_*`) canonicalizes one reference and decides resolution;
phase 2 (`gap_fill_bio`) adds best-effort background, never asserted as fact.
"""
import asyncio
import logging

from app.catalog.discogs_lookup import artist_info
from app.catalog.lastfm_lookup import (
    LastfmUnavailable,
    artist_bio,
    artist_top_tags,
    is_enabled as lastfm_enabled,
    track_top_tags,
)
from app.catalog.mb_lookup import resolve_artist, resolve_recording

from app.services.constraints.lookup_retry import (
    artist_variants,
    first_hit,
    song_variants,
)
from app.services.constraints.model import (
    BUILDER_TIMEOUT,
    ResolvedArtist,
    ResolvedSong,
)

logger = logging.getLogger(__name__)


async def _lastfm_tags(names: list[str], degraded: list[str]) -> list[str]:
    """Last.fm artist tags under the first spelling that answers; [] when none
    do, per the client's own no-data contract."""
    async def attempt(name: str) -> list[str]:
        try:
            return list(await artist_top_tags(name))
        except Exception as exc:  # contract says [] on failure; degrade if it leaks
            logger.warning("lastfm artist_top_tags failed for %r: %s: %s", name, type(exc).__name__, exc)
            degraded.append("lastfm_unavailable")
            return []

    return await first_hit(attempt, names) or []


async def _lastfm_track_tags(
    pairs: list[tuple[str, str]], degraded: list[str]
) -> list[str]:
    """Last.fm track tags under the first (title, artist) spelling that answers.
    Re-raises `LastfmUnavailable`: "no such recording" and "could not check" differ."""
    async def attempt(pair: tuple[str, str]) -> list[str]:
        return list(await track_top_tags(*pair))

    try:
        return await first_hit(attempt, pairs) or []
    except LastfmUnavailable as exc:
        logger.warning("lastfm track_top_tags unavailable for %r: %s", pairs, exc)
        degraded.append("lastfm_unavailable")
        raise


async def resolve_one_artist(
    name: str, degraded: list[str], gap_fill: bool = True
) -> ResolvedArtist:
    """Canonicalize one artist reference. `gap_fill=False` for exclude_artists:
    they only need a canonical name for comparison, not tags."""
    lookup_failed = False
    try:
        row = await resolve_artist(name)
    except Exception as exc:  # MusicBrainzUnavailable, or any surprise: no answer either way
        logger.warning("mb resolve_artist failed for %r: %s: %s", name, type(exc).__name__, exc)
        degraded.append("mb_unavailable")
        lookup_failed = True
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
        if gap_fill and (not artist.genres or not artist.tags):
            try:
                tags = await _lastfm_tags(artist_variants(artist), degraded)
            except asyncio.CancelledError:
                # Phase-1 hang guard: the canonicalization is already decided,
                # and the builder's bare fallback would report it as never run.
                return artist
            # MB builds genres and tags from disjoint sources, so either can be
            # empty while the other is present; each empty one gets the lookup.
            if not artist.tags:
                artist.tags = list(dict.fromkeys([*artist.tags, *tags]))
            if not artist.genres:
                artist.genres = list(dict.fromkeys([*artist.genres, *tags]))
        logger.debug(
            "resolved artist %r via mb: canonical=%r genres=%s tags=%s country=%s",
            name, artist.canonical_name, artist.genres, artist.tags, artist.country,
        )
        return artist

    # Only a confirmed absence justifies telling the listener the reference does
    # not exist. Built before the rescue so a cancelled rescue still carries it.
    miss = ResolvedArtist(
        query=name,
        resolved=False,
        canonical_name=name,
        lookup_failed=lookup_failed,
        mb_absent=not lookup_failed,
    )
    if gap_fill:
        # No MB row either way, so there is no second spelling to try. A tag hit
        # grounds the seed, which is all `resolved` claims, so both MB flags carry.
        try:
            tags = await _lastfm_tags([name], degraded)
        except asyncio.CancelledError:
            return miss
        if tags:
            logger.debug("resolved artist %r via lastfm tags only: tags=%s", name, tags)
            return ResolvedArtist(
                query=name,
                resolved=True,
                canonical_name=name,
                tags=tags,
                lookup_failed=miss.lookup_failed,
                mb_absent=miss.mb_absent,
            )
    return miss


async def resolve_one_song(entry: dict, degraded: list[str]) -> ResolvedSong:
    """Resolve one {"artist": may-be-empty, "title": required} seed. An MB miss
    falls back to Last.fm track tags when a key is configured."""
    query_artist = entry.get("artist") or None
    title = entry["title"]
    lookup_failed = False
    try:
        row = await resolve_recording(title, query_artist)
    except Exception as exc:  # see resolve_one_artist: MusicBrainzUnavailable or a surprise
        logger.warning("mb resolve_recording failed for %r: %s: %s", title, type(exc).__name__, exc)
        degraded.append("mb_unavailable")
        lookup_failed = True
        row = None

    if row is None:
        # No such recording vs. no answer, as in resolve_one_artist; built before
        # the rescue so a cancelled rescue still leaves MB's answer standing.
        miss = ResolvedSong(
            query_artist=query_artist,
            query_title=title,
            resolved=False,
            lookup_failed=lookup_failed,
        )
        if lookup_failed:
            # After an outage we know nothing either way, and grounding a seed
            # here would erase the distinction above.
            return miss
        if not lastfm_enabled():
            # With no rescue source configured MB's miss is the whole answer, and
            # `lookup_failed` would apologize for an integration never switched on.
            return miss
        # The two catalogs do not cover the same music, so the planner's own
        # strings get the same Last.fm rescue an unknown artist gets.
        rescued = ResolvedSong(
            query_artist=query_artist,
            query_title=title,
            resolved=True,
            canonical_title=title,
            artist_name=query_artist,
            lastfm_grounded=True,
        )
        try:
            rescued.tag_vector = await _lastfm_track_tags(
                song_variants(rescued), degraded
            )
        except LastfmUnavailable:
            # Half the lookup never ran, so the reference is unresolved without
            # being absent — `lookup_failed` keeps the reply off "no such song".
            miss.lookup_failed = True
            return miss
        except asyncio.CancelledError:
            return miss
        if rescued.tag_vector:
            logger.debug(
                "resolved song %r (artist=%r) via lastfm tags only: tags=%s",
                title, query_artist, rescued.tag_vector,
            )
            return rescued
        return miss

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
        # Title-only resolution is disclosed so the user can correct it.
        song.interpretation_note = (
            f"assumed '{song.canonical_title}' by {song.artist_name}"
        )
    logger.debug(
        "resolved song %r (artist=%r) via mb: canonical=%r artist=%r tags=%s",
        title, query_artist, song.canonical_title, song.artist_name, song.tag_vector,
    )
    return song


async def _discogs_attempt(name: str) -> dict | None:
    try:
        return await artist_info(name)
    except Exception as exc:  # contract says None on failure; fall back instead
        logger.warning("discogs artist_info failed for %r: %s: %s", name, type(exc).__name__, exc)
        return None


async def _lastfm_attempt(name: str) -> str | None:
    try:
        return await artist_bio(name)
    except Exception as exc:  # contract says None on failure; fall back instead
        logger.warning("lastfm artist_bio failed for %r: %s: %s", name, type(exc).__name__, exc)
        return None


async def _fill_bio(artist: ResolvedArtist) -> None:
    """Discogs (profile text plus structured `members`) races Last.fm's bio, each
    side applied as it finishes. Discogs's profile wins `.bio`; `members` is apart."""
    names = artist_variants(artist)
    discogs_task = asyncio.ensure_future(first_hit(_discogs_attempt, names))
    lastfm_task = asyncio.ensure_future(first_hit(_lastfm_attempt, names))
    pending = {discogs_task, lastfm_task}
    discogs_has_profile = False
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            if discogs_task in done:
                info = discogs_task.result()
                if info and info.get("profile"):
                    artist.bio = info.get("profile")
                    discogs_has_profile = True
                if info and info.get("members"):
                    artist.members = list(info.get("members"))
            if lastfm_task in done:
                bio = lastfm_task.result()
                if bio and not discogs_has_profile:
                    artist.bio = bio
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    if artist.bio or artist.members:
        bio_source = "discogs" if discogs_has_profile else ("lastfm" if artist.bio else "discogs-members-only")
        logger.debug(
            "bio gap-fill resolved for %r: source=%s bio=%r members=%s",
            artist.name, bio_source, (artist.bio or "")[:80], artist.members,
        )


async def _fill_track_tags(song: ResolvedSong) -> None:
    # MB recording tags + Last.fm track tags, deduped. `LastfmUnavailable`
    # propagates: no claim of ours rests on this phase-2 context.
    async def attempt(pair: tuple[str, str]) -> list[str]:
        return list(await track_top_tags(*pair))

    tags = await first_hit(attempt, song_variants(song)) or []
    song.tag_vector = list(dict.fromkeys([*song.tag_vector, *tags]))
    logger.debug(
        "track-tag gap-fill for %r (artist=%r): lastfm=%s tags=%s",
        song.canonical_title or song.query_title, song.artist_name, tags, song.tag_vector,
    )


def _note_timeout(degraded: list[str]) -> None:
    """Record that this gap-fill phase hit the hang guard, once — the bio race
    and the track-tag fill share one list, so a stall in either counts once."""
    if BUILDER_TIMEOUT not in degraded:
        degraded.append(BUILDER_TIMEOUT)


async def gap_fill_bio(
    artists: list[ResolvedArtist],
    songs: list[ResolvedSong],
    degraded: list[str],
    *,
    hang_guard_s: float,
) -> None:
    """Phase-2 gap-fill: artist background and song track tags, run concurrently
    under the hang guard. A miss or hang leaves the MB-only state plus a note."""
    bio_pairs = [
        (artist, asyncio.create_task(_fill_bio(artist)))
        for artist in artists
        if artist.resolved
    ]
    tag_tasks: list[asyncio.Task] = []
    if lastfm_enabled():
        # Track tags are Last.fm's alone: with no key there is no call to make,
        # and a task per song would report the raise as a failed gap-fill.
        tag_tasks = [
            asyncio.create_task(_fill_track_tags(song))
            for song in songs
            # A Last.fm-grounded song's vector already IS this lookup's answer,
            # so re-asking spends a round trip on a result already deduped in.
            if song.resolved and not song.lastfm_grounded and song_variants(song)
        ]
    if not bio_pairs and not tag_tasks:
        return
    await asyncio.gather(
        _wait_bio_pairs(bio_pairs, degraded, hang_guard_s),
        _wait_tag_tasks(tag_tasks, degraded, hang_guard_s),
    )


async def _wait_bio_pairs(
    pairs: list[tuple[ResolvedArtist, asyncio.Task]],
    degraded: list[str],
    hang_guard_s: float,
) -> None:
    if not pairs:
        return
    tasks = [task for _, task in pairs]
    done, pending = await asyncio.wait(tasks, timeout=hang_guard_s)
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        logger.warning(
            "bio gap-fill hung past %.1fs, %d/%d tasks still pending",
            hang_guard_s, len(pending), len(pairs),
        )
        _note_timeout(degraded)
    for task in done:
        if task.exception() is not None:
            logger.warning("bio gap-fill failed: %s", task.exception())
            degraded.append("bio_unavailable")
    # Outcome-based, not task-based: only a race that finished empty is a fact
    # about the artist; a cancelled one says nothing.
    absent = [
        artist.name for artist, task in pairs
        if not artist.bio
        and not artist.members
        and task not in pending
        and task.exception() is None
    ]
    if absent:
        logger.info(
            "bio gap-fill found no page for %d/%d artist(s): %s",
            len(absent), len(pairs), ", ".join(absent),
        )
        degraded.append("bio_absent")


async def _wait_tag_tasks(
    tasks: list[asyncio.Task], degraded: list[str], hang_guard_s: float
) -> None:
    if not tasks:
        return
    done, pending = await asyncio.wait(tasks, timeout=hang_guard_s)
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        logger.warning(
            "track-tag gap-fill hung past %.1fs, %d/%d tasks still pending",
            hang_guard_s, len(pending), len(tasks),
        )
        _note_timeout(degraded)
    for task in done:
        if task.exception() is not None:
            logger.warning("track-tag gap-fill failed: %s", task.exception())
            degraded.append("bio_unavailable")
