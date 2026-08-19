"""Seed canonicalization: MB resolution with Last.fm gap-fill (spec §5.1–§5.3).

Phase 1 (`resolve_one_*`) is per-reference MB canonicalization plus the tag
gap-fill that decides resolution itself (§5.1 "no MB/Last.fm hit" =
unresolved); the builder runs these in parallel under its own deadline.
Phase 2 (`gap_fill_bio`) is the budget-bounded network fan-out for §5.2
track tags and §5.1/§5.3 artist background — best-effort, run parallel to the
hint fan-out. Background text races Discogs (structured `members` plus a
`profile` bio) against Last.fm's prose bio concurrently, on its own
BIO_BUDGET_S ceiling independent of the tighter budget track tags use;
Discogs's profile wins `.bio` when present, its `members` applies regardless
so a members-only hit doesn't erase a Last.fm bio. Both are unverified
context, never asserted as fact downstream.

Lookups degrade to bare-name unresolved entries — an MB outage (the typed
`MusicBrainzUnavailable`, or any surprise from a resolver) is an infrastructure
failure, flagged on the entry as `lookup_failed`, noted in `degraded`, never a
500 (§6.2). A resolver returning None is the opposite case: MB answered and has
no such entity, recorded as `mb_absent` because the more_by branch can still
list that artist from a non-MB catalog (services/artist_discography.py).

Everything MB told us is committed to the returned entry BEFORE any gap-fill
call runs, and a gap-fill cancelled by the builder's phase-1 deadline returns
that entry rather than propagating the cancellation. The builder's bare fallback
stamps `lookup_failed` on every task it did not get a result from, so letting a
cancellation through would turn an answer we already hold into a technical
failure we never had.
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

from app.services.constraints.hints import HINT_BUDGET_S
from app.services.constraints.lookup_retry import (
    artist_variants,
    first_hit,
    song_variants,
)
from app.services.constraints.model import ResolvedArtist, ResolvedSong

logger = logging.getLogger(__name__)

# Owner-approved deviation from §14 (constraint-builder stage locked at 1.5s
# p95): the Discogs-first bio/members race gets its own, longer ceiling.
# Measured real Discogs artist_info latency is 2.6-3.1s on a hit; 5.0s gives
# real margin. Only `_fill_bio` tasks use this — track-tag gap-fill stays on
# the caller's tighter `budget`.
BIO_BUDGET_S = 5.0


async def _lastfm_tags(names: list[str], degraded: list[str]) -> list[str]:
    """Last.fm artist tags under the first spelling that answers (lookup_retry);
    [] when none do, per the client's own no-data contract."""
    async def attempt(name: str) -> list[str]:
        try:
            return list(await artist_top_tags(name))
        except Exception as exc:  # contract says [] on failure; degrade if it leaks
            logger.warning("lastfm artist_top_tags failed for %r: %s", name, exc)
            degraded.append("lastfm_unavailable")
            return []

    return await first_hit(attempt, names) or []


async def _lastfm_track_tags(
    pairs: list[tuple[str, str]], degraded: list[str]
) -> list[str]:
    """Last.fm track tags under the first (title, artist) spelling that answers
    (lookup_retry); [] when Last.fm holds none for any of them.

    Re-raises `LastfmUnavailable` after noting the degrade: the caller's choice
    between "no such recording" and "we could not check" is the difference
    between blaming the reference and blaming us, and one unreachable client
    makes the alternate spellings unreachable too — there is nothing left to
    retry under.
    """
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
        logger.warning("mb resolve_artist failed for %r: %s", name, exc)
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
        if gap_fill and not artist.genres and not artist.tags:
            try:
                artist.tags = await _lastfm_tags(artist_variants(artist), degraded)
            except asyncio.CancelledError:
                # Phase-1 deadline. The canonicalization is already decided, and
                # returning it beats the builder's bare fallback, which reports
                # every result it did not get as a lookup that never ran.
                return artist
        logger.debug(
            "resolved artist %r via mb: canonical=%r genres=%s tags=%s country=%s",
            name, artist.canonical_name, artist.genres, artist.tags, artist.country,
        )
        return artist

    # `lookup_failed` separates "MB has no such artist" from "MB never
    # answered": only the first justifies telling the listener the reference
    # does not exist (§6.2 degrade is visible, never silent), and it is the
    # confirmed absence that lets the more_by discography fallback list an
    # artist nothing else grounded. Built before the rescue below so a cancelled
    # rescue still carries it.
    miss = ResolvedArtist(
        query=name,
        resolved=False,
        canonical_name=name,
        lookup_failed=lookup_failed,
        mb_absent=not lookup_failed,
    )
    if gap_fill:
        # No MB row either way (confirmed absence or outage), so there is no
        # second spelling to fall back to. The rescue runs regardless of which:
        # a tag hit grounds the seed, which is all `resolved` claims — it says
        # nothing about MB, so BOTH of MB's flags carry over untouched. Keeping
        # `lookup_failed` is what stops an outage from reading as a resolved
        # artist MB simply had nothing to add about: the more_by discography
        # listing depends on MB's answer, and without the flag it saw neither a
        # row id nor a confirmed absence and reported an artist with no
        # recordings for a database that was never asked
        # (services/artist_discography.py).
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
    """Resolve one {"artist": may-be-empty, "title": required} seed (§5.2).

    An MB hit gives the canonical names and an MB tag vector that Last.fm track
    tags supplement in phase 2. An MB miss falls back to those track tags as the
    grounding itself, exactly as resolve_one_artist falls back to artist tags —
    when Last.fm is configured at all. Without a key there is no second opinion
    to get, and MB's confirmed miss stands as the answer."""
    query_artist = entry.get("artist") or None
    title = entry["title"]
    lookup_failed = False
    try:
        row = await resolve_recording(title, query_artist)
    except Exception as exc:  # see resolve_one_artist: MusicBrainzUnavailable or a surprise
        logger.warning("mb resolve_recording failed for %r: %s", title, exc)
        degraded.append("mb_unavailable")
        lookup_failed = True
        row = None

    if row is None:
        # Same distinction as resolve_one_artist: no such recording vs. no
        # answer. Built before the rescue runs, so a rescue the builder's
        # phase-1 deadline cancels still leaves MB's answer standing instead of
        # falling through to the builder's `lookup_failed` bare entry.
        miss = ResolvedSong(
            query_artist=query_artist,
            query_title=title,
            resolved=False,
            lookup_failed=lookup_failed,
        )
        if lookup_failed:
            # After an outage we know nothing either way, and grounding a seed
            # there would erase the distinction above.
            return miss
        if not lastfm_enabled():
            # No rescue source is configured, so MB's confirmed miss is the
            # whole answer: the recording is absent, not unchecked. Stamping
            # `lookup_failed` here would put a technical apology and a "try
            # again" in front of the listener over an optional integration that
            # was never switched on (lastfm_lookup.is_enabled).
            return miss
        # MB answered and holds no such recording — but the two catalogs do not
        # cover the same music, so the planner's own strings get the same
        # Last.fm rescue an unknown artist gets. Nothing was canonicalized, so
        # song_variants has a single spelling to offer (as resolve_one_artist's
        # `[name]`) and drops a pair with no artist: a title-only reference is
        # not track-lookupable and stays unresolved.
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
            # being absent: `lookup_failed` is what keeps the reply off the
            # "we hold no such song" claim (see ResolvedSong.lookup_failed).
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
        # §5.2: title-only resolution is disclosed so the user can correct it.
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
        logger.warning("discogs artist_info failed for %r: %s", name, exc)
        return None


async def _lastfm_attempt(name: str) -> str | None:
    try:
        return await artist_bio(name)
    except Exception as exc:  # contract says None on failure; fall back instead
        logger.warning("lastfm artist_bio failed for %r: %s", name, exc)
        return None


async def _fill_bio(artist: ResolvedArtist) -> None:
    """Discogs (profile text plus structured `members`) races Last.fm's prose
    bio concurrently — bio tasks share the BIO_BUDGET_S ceiling, so a slow
    Discogs call can no longer starve Last.fm of its turn. Discogs's profile
    text always wins `.bio` when present (§5.1/§5.3); Discogs's `members` is
    applied independently of `.bio`, since group/band entries routinely carry
    members with no profile text — that must not overwrite an already-applied
    (or not-yet-arrived) Last.fm bio. Results are applied as each side
    finishes (not after both complete) so that if the outer budget cancels
    this fill while Discogs is still running, an already-arrived Last.fm bio
    is not thrown away with it. A failure on either side falls through to the
    other rather than aborting the fill. Both sides treat native-script and
    romanized artist names as distinct entries, so each runs the lookup_retry
    sequence internally: canonical name first, the planner's original string
    once if that came back empty."""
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
    # §5.2: tag vector = MB recording tags + Last.fm track tags (deduped).
    # MB's canonicalization and the planner's own strings can name the same
    # track in different scripts, which Last.fm indexes separately, so an empty
    # answer under the canonical pair retries under the original (lookup_retry).
    # `LastfmUnavailable` propagates: this is phase-2 best-effort context on an
    # already-resolved song, so the outage costs nothing but a `bio_unavailable`
    # note from `_wait_tag_tasks` — no claim of ours rests on it.
    async def attempt(pair: tuple[str, str]) -> list[str]:
        return list(await track_top_tags(*pair))

    tags = await first_hit(attempt, song_variants(song)) or []
    song.tag_vector = list(dict.fromkeys([*song.tag_vector, *tags]))


async def gap_fill_bio(
    artists: list[ResolvedArtist],
    songs: list[ResolvedSong],
    degraded: list[str],
    budget: float = HINT_BUDGET_S,
) -> None:
    """Phase-2 gap-fill: Discogs/Last.fm background for resolved artists
    (§5.1/§5.3) and Last.fm track tags folded into song tag vectors (§5.2),
    run concurrently with each other but on two independent budgets — bio
    fetches get BIO_BUDGET_S (owner-approved deviation, see its docstring),
    track tags stay on the caller's `budget`. Best-effort — a miss or
    timeout leaves the MB-only state, with a `degraded` note per §6.2's
    logged-never-silent discipline.
    """
    bio_pairs = [
        (artist, asyncio.create_task(_fill_bio(artist)))
        for artist in artists
        if artist.resolved
    ]
    tag_tasks: list[asyncio.Task] = []
    if lastfm_enabled():
        # Track tags are Last.fm's alone, so with no key configured there is no
        # call to make — and one task per song would report a source that was
        # never switched on as a failed gap-fill (`_wait_tag_tasks` degrades on
        # the raise).
        tag_tasks = [
            asyncio.create_task(_fill_track_tags(song))
            for song in songs
            # A Last.fm-grounded song's vector already IS this lookup's answer
            # for the one spelling it has (phase 1), so re-asking would spend
            # the budget on a call whose result is already deduped in.
            if song.resolved and not song.lastfm_grounded and song_variants(song)
        ]
    if not bio_pairs and not tag_tasks:
        return
    await asyncio.gather(
        _wait_bio_pairs(bio_pairs, degraded),
        _wait_tag_tasks(tag_tasks, degraded, budget),
    )


async def _wait_bio_pairs(
    pairs: list[tuple[ResolvedArtist, asyncio.Task]], degraded: list[str]
) -> None:
    if not pairs:
        return
    tasks = [task for _, task in pairs]
    done, pending = await asyncio.wait(tasks, timeout=BIO_BUDGET_S)
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    for task in done:
        if task.exception() is not None:
            logger.warning("bio gap-fill failed: %s", task.exception())
            degraded.append("bio_unavailable")
    # Outcome-based, not task-based: an artist whose Discogs half merely
    # didn't finish while Last.fm's already landed must not be flagged.
    # Only artists left with nothing at all count as timed out.
    empty = [artist.name for artist, _ in pairs if not artist.bio and not artist.members]
    if empty:
        logger.warning(
            "bio gap-fill produced nothing within %.1fs for %d/%d artist(s): %s",
            BIO_BUDGET_S, len(empty), len(pairs), ", ".join(empty),
        )
        degraded.append("bio_timeout")


async def _wait_tag_tasks(
    tasks: list[asyncio.Task], degraded: list[str], budget: float
) -> None:
    if not tasks:
        return
    done, pending = await asyncio.wait(tasks, timeout=budget)
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        logger.warning(
            "track-tag gap-fill timed out after %.1fs, %d/%d tasks still pending",
            budget, len(pending), len(tasks),
        )
        degraded.append("bio_timeout")
    for task in done:
        if task.exception() is not None:
            logger.warning("track-tag gap-fill failed: %s", task.exception())
            degraded.append("bio_unavailable")
