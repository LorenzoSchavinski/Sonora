"""One retry under the alternate spelling for name-keyed external lookups.

Last.fm, Deezer and Discogs index "ヨルシカ" and "Yorushika" as distinct pages, so
an empty result earns one retry under the planner's string — across scripts only.
"""
from collections.abc import Awaitable, Callable, Iterable
from typing import TypeVar

from app.catalog.text_normalize import opposite_scripts
from app.services.constraints.model import ResolvedArtist, ResolvedSong

V = TypeVar("V")
R = TypeVar("R")


async def first_hit(
    attempt: Callable[[V], Awaitable[R]], variants: Iterable[V]
) -> R | None:
    """Call `attempt` per variant in order; the first non-empty result wins.
    None when every variant came back empty, matching the lookup clients."""
    for variant in variants:
        result = await attempt(variant)
        if result:
            return result
    return None


def artist_variants(artist: ResolvedArtist) -> list[str]:
    """Names to try for an artist-keyed lookup: MB's canonical name first, then
    the planner's original string when it is the other script's spelling."""
    if not opposite_scripts(artist.name, artist.query):
        return [artist.name]
    return [artist.name, artist.query]


def song_variants(song: ResolvedSong) -> list[tuple[str, str]]:
    """(title, artist) pairs for a track-keyed lookup, canonicalization first.
    Artist-less pairs are dropped, so an empty list means the song is unlookupable."""
    canonical = (
        song.canonical_title or song.query_title,
        song.artist_name or song.query_artist,
    )
    original = (song.query_title, song.query_artist)
    crossed = any(
        opposite_scripts(a or "", b or "") for a, b in zip(canonical, original)
    )
    pairs = [canonical, original] if crossed else [canonical]
    return [pair for pair in pairs if pair[1]]
