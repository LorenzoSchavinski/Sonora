from __future__ import annotations

import asyncio
import hashlib
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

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

# Most recordings one turn may draw, whatever the caller asks for: the sample
# is verified track by track downstream, so the cap is what keeps a prolific
# artist from turning one "more by X" into hundreds of catalog lookups.
_MAX_SAMPLE = 30
# How many tracks the non-MB fallback asks each source for. Deliberately far
# deeper than one turn can spend: the draw over it is uniform, so the window's
# depth is the whole defence against the endpoints' popularity ordering
# (PR-4 — see `_fallback_discography` and the sample below).
_FALLBACK_WINDOW = 100
# Ceiling on the whole branch. A HANG GUARD, NOT A TUNED BUDGET: spec §14 sets
# the real per-stage budgets from measured telemetry, and this number is
# deliberately far above any plausible duration of an MB discography read plus
# the fallback chain. Its only job is to stop one stalled provider from holding
# a batch measurement campaign open forever. Do not read it as a §14 decision.
_HANG_GUARD_S = 120.0

# Both non-MB listing endpoints share one shape: (name, window) -> (credit,
# title) pairs, raising their own typed unavailability when they never answered.
_ListTracks = Callable[[str, int], Awaitable[list[tuple[str, str]]]]


@dataclass(frozen=True)
class _Discography:
    """What the non-MB chain came back with.

    `served_by` and `listed_by` answer different questions and §12 needs both:
    which catalog a claim about these tracks may speak for, and which catalogs
    ANSWERED ABOUT THIS ARTIST at all. An empty `pairs` under a non-empty
    `listed_by` is an artist the catalogs answered about and hold nothing for —
    a fact about the artist. An empty one under an empty `listed_by` is a chain
    that established nothing.

    A source can leave the chain without appearing in either `listed_by` or
    `unavailable`: one that was reached but could not confirm the artist's
    identity (`DeezerIdentityUnconfirmed`) answered about somebody else, so it
    is neither a catalog that spoke about this artist nor a catalog that was
    down. It is simply absent from what the turn may claim.
    """
    pairs: list[tuple[str, str]]
    served_by: str | None
    listed_by: list[str]
    unavailable: bool


def _listing_sources() -> list[tuple[str, _ListTracks]]:
    """The non-MB listing chain for this turn, in order.

    Last.fm leads: the pilot behind this fallback found it answered for every
    corpus bucket, while Deezer missed part of the long tail. It drops out of
    the chain entirely when no API key is configured — a source nobody switched
    on has not failed, and must never be reported to the listener as one.
    Deezer's API needs no key, so it is always in the chain.
    """
    sources: list[tuple[str, _ListTracks]] = []
    if lastfm_enabled():
        sources.append(("lastfm", lastfm_top_tracks))
    sources.append(("deezer", deezer_top_tracks))
    return sources


async def more_by_artist_proposals(
    focus: ResolvedArtist,
    session_id: str,
    limit: int = _MAX_SAMPLE,
    *,
    blocklist: set[tuple[str, str]],
    degraded: list[str],
) -> ProposalBatch:
    """A session-stable random sample of the focus artist's UNHEARD
    discography (§5.3).

    MusicBrainz lists the discography whenever the focus carries an MB row id.
    Without one, `_fallback_discography` lists the artist from a non-MB source
    on either of two grounds: MB confirmed it does not hold them (`mb_absent`),
    or something else established that they exist (`resolved` — the Last.fm tag
    rescue in seed_resolution, which grounds the reference during an MB outage
    without ever getting MB's answer). The confirmed absence stands on its own
    even when that rescue came up empty, because the rescue reads tags and this
    reads recordings: an artist it found no tags for is exactly an artist the
    fallback still owes a listing. Only a focus that is neither — MB never
    answered AND nothing grounded the name — reaches no path at all: there is
    nothing to list and nothing true to say about the catalog, which is what an
    empty batch with no `fallback_source` reports.

    Already-heard recordings are removed BEFORE the draw, so a second "more by
    X" in the same session rotates into the rest of the catalog instead of
    re-drawing the tracks the first turn already spent. The seed stays
    `session_id:artist`, which now means: one session, one artist and one
    heard-state always produce the same sample, and the heard-state is what
    advances between turns.

    `raw_count` and `blocklisted` separate the two ways `tracks` can come back
    empty — an artist no source holds recordings for, and an artist whose whole
    discography the listener has already heard. §12's more_by cause line reads
    exactly that difference (`_focus_cause`), `fallback_source` tells it which
    catalog the claim may speak for, `listed_by` tells it which catalogs
    answered about this artist, and `fallback_unavailable` tells it when the
    emptiness is not a fact about the artist at all.

    MusicBrainzUnavailable propagates: the caller must be able to tell that
    apart from an empty discography before it explains the dead end. The
    fallback sources' own outages do not — they are absorbed into
    `fallback_unavailable` and `degraded`, because a second source may still
    answer for the same artist. A branch that breaches `_HANG_GUARD_S` is
    absorbed the same way: nothing was listed, so the empty batch is a fact
    about us rather than about the artist's catalog, and the guard cannot say
    which link stalled anyway.
    """
    try:
        return await asyncio.wait_for(
            _sample_discography(focus, session_id, limit, blocklist, degraded),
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


async def _sample_discography(
    focus: ResolvedArtist,
    session_id: str,
    limit: int,
    blocklist: set[tuple[str, str]],
    degraded: list[str],
) -> ProposalBatch:
    if limit <= 0:
        return ProposalBatch(tracks=[], raw_count=0, blocklisted=0, malformed=0)

    fallback_unavailable = False
    listed_by: list[str] = []
    if focus.artist_id is not None:
        rows = await list_artist_recordings(focus.artist_id)
        pairs = [
            (row.get("artist_name") or focus.name, row["title"])
            for row in sorted(rows, key=lambda item: item["recording_id"])
        ]
        fallback_source = None
        identity = focus.mbid or str(focus.artist_id)
    elif focus.mb_absent or focus.resolved:
        listing = await _fallback_discography(focus.name, degraded)
        pairs = listing.pairs
        fallback_source = listing.served_by
        listed_by = listing.listed_by
        fallback_unavailable = listing.unavailable
        # No MB identifier exists for this artist, so the seed is keyed on the
        # normalized name: stable across the turns of a session (the focus is
        # canonicalized once per turn from the same planner string) and
        # distinct per artist, which is all the draw needs of it.
        identity = normalize_dedup_key(focus.name)
    else:
        # No row id, no confirmed absence and nothing else grounded the
        # reference: MB never answered for it (`lookup_failed`) and the Last.fm
        # tag rescue came up empty too, so there is nothing to list from and no
        # artist we have established exists. Listing anyway would spend the turn
        # on a name we cannot attribute to anyone.
        return ProposalBatch(tracks=[], raw_count=0, blocklisted=0, malformed=0)

    # MB canonicalizes to the artist's native script while the blocklist keys
    # were persisted from catalog spellings, so identity is widened at
    # comparison time rather than romanized on disk (see alias_index) — the same
    # test the proposer applies to its own suggestions. The whole discography is
    # registered as probes first: that widening only holds when a romanization
    # names one recording, so two recordings sharing one keep their exact
    # identity instead of both folding onto a single stored row.
    heard = TrackAliasIndex(blocklist, probes=pairs)
    unheard = [
        ProposedTrack(artist=artist, title=title)
        for artist, title in pairs
        if (artist, title) not in heard
    ]

    seed_material = f"{session_id}:{identity}".encode("utf-8")
    seed = int.from_bytes(hashlib.sha256(seed_material).digest(), "big")
    # Uniform over the whole population, never its head. On the MB path that is
    # simply how a discography is sampled; on the fallback path it is what PR-4
    # requires — the sources rank by plays and fans, and a head-weighted draw
    # would let that ranking decide what gets recommended.
    sample = random.Random(seed).sample(
        unheard, min(limit, _MAX_SAMPLE, len(unheard))
    )
    return ProposalBatch(
        tracks=sample,
        raw_count=len(pairs),
        blocklisted=len(pairs) - len(unheard),
        malformed=0,
        fallback_source=fallback_source,
        listed_by=listed_by,
        fallback_unavailable=fallback_unavailable,
    )


async def _fallback_discography(name: str, degraded: list[str]) -> _Discography:
    """(credit, title) pairs for an artist MusicBrainz does not hold, from the
    first configured non-MB source that answers with any.

    A source that is unreachable raises rather than answering empty, so the
    chain moves on to the next one while recording the outage — under it an
    empty result is evidence about us, not about the artist, and §12 must not
    report it as the latter. A source that answers is recorded either way, in
    `listed_by`: without it two catalogs answering "we hold nothing" are
    indistinguishable from two catalogs nobody asked, and §12 would tell the
    listener their artist's recordings were never listed after listing them
    twice.

    A source that answered about an artist it could not identify as ours is
    neither of those, and is dropped from the turn entirely: it goes into
    neither `listed_by` (it never spoke about this artist) nor `unavailable` (it
    was reachable, and nothing is degraded). Deezer's fuzzy `/search/artist` is
    the case in hand — counting its empty window as a listing was how an artist
    it merely failed to find became an artist it holds nothing for.

    The per-source catch is broad on purpose. A malformed provider payload
    breaking one client's parsing is that source missing, exactly like the
    outage it raises for, and the chain still has another to try; letting it
    escape would fail the whole turn on a shape we could have skipped (same
    reasoning as the enrichment cascade's `_fetch`). asyncio.CancelledError
    derives from BaseException, so the builder's deadline still propagates.

    Credits are reduced to the lead artist before anything downstream sees them:
    these endpoints spell collaborations out ("X feat. Y") while the catalog
    verifier matches proposals against the primary artist alone, so an unparsed
    credit fails strict matching for a track that really is there.

    Sorted by dedup key rather than kept in source order. What comes back is
    ranked by plays or fans, and PR-4 forbids that ranking shaping
    recommendations: sorting discards it outright, and makes the population the
    seeded draw runs over independent of how the endpoint happened to rank the
    artist today.
    """
    listed_by: list[str] = []
    unavailable = False
    for source, fetch in _listing_sources():
        try:
            listed = await fetch(name, _FALLBACK_WINDOW)
        except DeezerIdentityUnconfirmed as exc:
            # Caught ahead of the broad handler below because it is not a
            # failure: the source answered, about people who are not this
            # artist. Nothing is degraded and nothing is recorded — whatever it
            # holds is not evidence either way about the name we were asked for.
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
                pairs=sorted(pairs, key=lambda pair: track_key(*pair)),
                served_by=source,
                listed_by=listed_by,
                unavailable=unavailable,
            )
    return _Discography(
        pairs=[], served_by=None, listed_by=listed_by, unavailable=unavailable
    )
