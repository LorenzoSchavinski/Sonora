from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.deezer_lookup import (
    DeezerIdentityUnconfirmed,
    artist_top_tracks as deezer_top_tracks,
)
from app.catalog.lastfm_lookup import (
    artist_top_tracks as lastfm_top_tracks,
    is_enabled as lastfm_enabled,
)
from app.catalog.mb_lookup import list_artist_recordings
from app.catalog.text_normalize import normalize_dedup_key, primary_credit, track_key
from app.services.constraints.model import ResolvedArtist
from app.services.proposer import ProposalBatch, ProposedTrack

logger = logging.getLogger(__name__)

# Most recordings one turn may draw: each is verified downstream, so this is
# what keeps a prolific artist from becoming hundreds of catalog lookups.
_MAX_SAMPLE = 30
# How many tracks the non-MB fallback asks each source for; the window's depth
# is the only defence against the endpoints' popularity ordering.
_FALLBACK_WINDOW = 100
# Stops one stalled provider from holding a turn open forever. A hang guard, not
# a budget — it sits far above any plausible MB read plus the fallback chain.
_HANG_GUARD_S = 30.0

# Both non-MB listing endpoints share one shape: (name, window) -> (credit,
# title) pairs, raising their own typed unavailability when they never answered.
_ListTracks = Callable[[str, int], Awaitable[list[tuple[str, str]]]]


def _recording_pair(row: Any) -> tuple[int, tuple[str, str]] | None:
    """Return one well-shaped MB row, or reject it before sorting/indexing."""
    if not isinstance(row, dict):
        return None
    recording_id = row.get("recording_id")
    title = row.get("title")
    artist = row.get("artist_name")
    if (
        isinstance(recording_id, bool)
        or not isinstance(recording_id, int)
        or recording_id <= 0
        or not isinstance(title, str)
        or not title.strip()
        or not isinstance(artist, str)
        or not artist.strip()
    ):
        return None
    primary_artist = primary_credit(artist).strip()
    if not primary_artist:
        return None
    return recording_id, (primary_artist, title.strip())


@dataclass(frozen=True)
class _Discography:
    """What the non-MB chain came back with: `served_by` names the catalog a
    claim may speak for, `listed_by` every catalog that answered at all."""
    pairs: list[tuple[str, str]]
    served_by: str | None
    listed_by: list[str]
    unavailable: bool


def _listing_sources() -> list[tuple[str, _ListTracks]]:
    """The non-MB listing chain for this turn, in order. Last.fm leads and drops
    out without an API key: a source nobody switched on has not failed."""
    sources: list[tuple[str, _ListTracks]] = []
    if lastfm_enabled():
        sources.append(("lastfm", lastfm_top_tracks))
    sources.append(("deezer", deezer_top_tracks))
    return sources


async def more_by_artist_proposals(
    focus: ResolvedArtist,
    profile_id: int,
    limit: int = _MAX_SAMPLE,
    *,
    blocklist: set[tuple[str, str]],
    degraded: list[str],
) -> ProposalBatch:
    """A profile-stable random sample of the focus artist's UNHEARD discography,
    listed by MB when the focus carries a row id and by the non-MB chain if not."""
    try:
        return await asyncio.wait_for(
            _sample_discography(focus, profile_id, limit, blocklist, degraded),
            _HANG_GUARD_S,
        )
    except TimeoutError:
        logger.warning(
            "more_by discography for %r exceeded the %.0fs hang guard",
            focus.name,
            _HANG_GUARD_S,
        )
        degraded.append("discography_timeout")
        return ProposalBatch(
            tracks=[],
            raw_count=0,
            blocklisted=0,
            malformed=0,
            fallback_unavailable=True,
        )


def _draw_priority(seed_material: bytes, key: tuple[str, str]) -> int:
    """A track's random lot under this turn's seed, hashed from its canonical
    identity so a reorder or a larger `limit` leaves other lots where they were."""
    digest = hashlib.blake2b(
        seed_material + b"\x00" + "\x00".join(key).encode("utf-8"),
        digest_size=8,
    ).digest()
    return int.from_bytes(digest, "big")


async def _sample_discography(
    focus: ResolvedArtist,
    profile_id: int,
    limit: int,
    blocklist: set[tuple[str, str]],
    degraded: list[str],
) -> ProposalBatch:
    if limit <= 0:
        return ProposalBatch(tracks=[], raw_count=0, blocklisted=0, malformed=0)

    fallback_unavailable = False
    listed_by: list[str] = []
    malformed = 0
    if focus.artist_id is not None:
        rows = await list_artist_recordings(focus.artist_id)
        valid_rows: list[tuple[int, tuple[str, str]]] = []
        seen_recording_ids: set[int] = set()
        for row in rows:
            parsed = _recording_pair(row)
            if parsed is None:
                malformed += 1
                continue
            recording_id, pair = parsed
            if recording_id in seen_recording_ids:
                malformed += 1
                continue
            seen_recording_ids.add(recording_id)
            valid_rows.append((recording_id, pair))
        pairs = [pair for _recording_id, pair in sorted(valid_rows)]
        fallback_source = None
        identity = focus.mbid or str(focus.artist_id)
    elif focus.mb_absent or focus.resolved:
        listing = await _fallback_discography(focus.name, degraded)
        pairs = listing.pairs
        fallback_source = listing.served_by
        listed_by = listing.listed_by
        fallback_unavailable = listing.unavailable
        # No MB identifier, so the seed keys on the normalized name: stable
        # across a session's turns and distinct per artist.
        identity = normalize_dedup_key(focus.name)
    else:
        # No row id, no confirmed absence, nothing else grounded the reference:
        # listing would spend the turn on a name we cannot attribute to anyone.
        return ProposalBatch(tracks=[], raw_count=0, blocklisted=0, malformed=0)

    # Variants one canonical key folds together are one track downstream, and
    # `pairs` arrives totally ordered, so the surviving spelling is deterministic.
    distinct: dict[tuple[str, str], tuple[str, str]] = {}
    for pair in pairs:
        distinct.setdefault(track_key(*pair), pair)
    pairs = list(distinct.values())

    # MB canonicalizes to the native script while blocklist keys were persisted
    # from catalog spellings, so identity widens at comparison time.
    heard = TrackAliasIndex(blocklist, probes=pairs)
    unheard = [pair for pair in pairs if pair not in heard]

    seed_material = f"{profile_id}:{identity}".encode("utf-8")
    # Smallest-priority-first over the whole population, never its head: the
    # sources rank by plays, which must not decide what gets recommended.
    ranked = sorted(
        unheard, key=lambda pair: _draw_priority(seed_material, track_key(*pair))
    )
    sample = [
        ProposedTrack(artist=artist, title=title)
        for artist, title in ranked[: min(limit, _MAX_SAMPLE)]
    ]
    return ProposalBatch(
        tracks=sample,
        raw_count=len(pairs),
        blocklisted=len(pairs) - len(unheard),
        malformed=malformed,
        fallback_source=fallback_source,
        listed_by=listed_by,
        fallback_unavailable=fallback_unavailable,
    )


async def _fallback_discography(name: str, degraded: list[str]) -> _Discography:
    """(credit, title) pairs for an artist MusicBrainz does not hold, from the
    first configured non-MB source that answers with any."""
    listed_by: list[str] = []
    unavailable = False
    for source, fetch in _listing_sources():
        try:
            listed = await fetch(name, _FALLBACK_WINDOW)
        except DeezerIdentityUnconfirmed as exc:
            # Not a failure: the source answered, about somebody else. Nothing
            # degraded, nothing recorded.
            logger.info(
                "%s could not confirm the identity of %r, skipping: %s",
                source,
                name,
                exc,
            )
            continue
        except Exception as exc:
            logger.warning("%s discography listing unavailable for %r: %s", source, name, exc)
            degraded.append(f"{source}_unavailable")
            unavailable = True
            continue
        listed_by.append(source)
        if listed:
            pairs = [(primary_credit(credit), title) for credit, title in listed]
            return _Discography(
                # The raw-pair tail makes the order total: on `track_key` alone
                # two variants of one song tie, leaving the winner to the source.
                pairs=sorted(pairs, key=lambda pair: (*track_key(*pair), *pair)),
                served_by=source,
                listed_by=listed_by,
                unavailable=unavailable,
            )
    return _Discography(
        pairs=[], served_by=None, listed_by=listed_by, unavailable=unavailable
    )
