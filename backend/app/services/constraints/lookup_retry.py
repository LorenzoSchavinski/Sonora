"""One retry under the alternate spelling for name-keyed external lookups.

MusicBrainz canonicalizes an artist to their native script while the planner's
own string is usually the romanized form the user typed. Last.fm, Deezer and
Discogs index those as DISTINCT entities — "ヨルシカ" and "Yorushika" are two
pages, and typically only one of them carries the tags, bio or similar-artist
list we came for — so a miss under the canonical name is worth exactly one
attempt under the original query string.

Policy, generalized from the `_fill_bio` fix: at most two attempts, the second
only when the first came back empty AND the two spellings are proven OPPOSITE
script representations of each other. The script gate is the same one the rest
of the cross-script mechanism uses, and it is what keeps the retry on the case
it was written for: two Latin spellings ("radiohead" vs "Radiohead") name the
same page on every one of these services, so a second call there buys nothing
but latency and rate limit. Every caller runs under a stage budget, so the
retry can be cancelled mid-flight — best-effort context, not an error (§6.2).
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
    """Call `attempt` once per variant, in order; the first non-empty result
    wins. None when every variant came back empty, matching the "no data"
    contract of the lookup clients themselves."""
    for variant in variants:
        result = await attempt(variant)
        if result:
            return result
    return None


def artist_variants(artist: ResolvedArtist) -> list[str]:
    """Names to try for an artist-keyed lookup: MB's canonical name first (it
    names the right entity), then the planner's original string when that one
    is the other script's spelling of it."""
    if not opposite_scripts(artist.name, artist.query):
        return [artist.name]
    return [artist.name, artist.query]


def song_variants(song: ResolvedSong) -> list[tuple[str, str]]:
    """(title, artist) pairs for a track-keyed lookup, MB's canonicalization
    first, then the planner's own strings when either half of the pair crossed
    scripts under canonicalization. A pair without an artist is dropped — every
    track-keyed client needs both halves — which is also what makes an empty
    list mean "not lookupable".
    """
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
