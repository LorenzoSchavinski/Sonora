"""Related-artist hint fan-out for seed grounding (spec §5.1, §6.2).

Hints are low-trust context, never candidates. Each list is shuffled with a
seeded PRNG so the popularity ORDERING of external sources is destroyed and
only membership survives (PR-4); the seed is a stable hash — never the
built-in hash(), which varies per process under PYTHONHASHSEED.
"""
import asyncio
import hashlib
import logging
import random

from app.catalog.deezer_lookup import related_artists
from app.catalog.lastfm_lookup import similar_artists
from app.catalog.mb_lookup import artist_relationships, artist_tag_neighbors
from app.catalog.text_normalize import normalize_dedup_key

from app.services.constraints.model import HintList, ResolvedArtist

logger = logging.getLogger(__name__)

# Overall fan-out budget; §14 gives the whole builder 1.5 s p95. [TUNE]
HINT_BUDGET_S = 1.0

# Fixed order: cross-source dedup keeps a name in the first source listing it.
_SOURCES = ("mb_tag_neighbors", "mb_relationships", "lastfm_similar", "deezer_related")


async def _fetch(source: str, seed: ResolvedArtist) -> tuple[str, list[str]]:
    if source == "mb_tag_neighbors":
        rows = await artist_tag_neighbors(seed.artist_id)
        return source, [row["name"] for row in rows]
    if source == "mb_relationships":
        return source, await artist_relationships(seed.artist_id)
    if source == "lastfm_similar":
        return source, await similar_artists(seed.name)
    return source, await related_artists(seed.name)


def _source_eligible(source: str, seed: ResolvedArtist) -> bool:
    if not seed.resolved:
        return False
    if source in ("mb_tag_neighbors", "mb_relationships"):
        return seed.artist_id is not None
    return bool(seed.name)


def _shuffle_seed(session_id: str, names: list[str]) -> int:
    digest = hashlib.sha256("|".join([session_id, *sorted(names)]).encode()).digest()
    return int.from_bytes(digest[:8], "big")


async def gather_hints(
    seeds: list[ResolvedArtist],
    session_id: str,
    blocked_keys: set[str],
    degraded: list[str],
    budget: float = HINT_BUDGET_S,
) -> list[HintList]:
    """Run each eligible source for every resolved seed in parallel, inside the
    budget (the builder passes its remaining deadline, capped at the default).
    MusicBrainz sources require an artist id; name-based sources do not. Timeouts
    and failures yield partial hints plus a `degraded` note.

    `blocked_keys` is the ARTIST-level block set (seed artists ∪ exclusions);
    the track-keyed active blocklist deliberately does not filter hints.
    """
    tasks = [
        asyncio.create_task(_fetch(source, seed))
        for seed in seeds
        for source in _SOURCES
        if _source_eligible(source, seed)
    ]
    if not tasks:
        return []
    done, pending = await asyncio.wait(tasks, timeout=budget)
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        degraded.append("hints_timeout")

    by_source: dict[str, list[str]] = {source: [] for source in _SOURCES}
    for task in done:
        if task.exception() is not None:
            logger.warning("hint fetch failed: %s", task.exception())
            degraded.append("hint_failed")
            continue
        source, names = task.result()
        by_source[source].extend(names)

    hints: list[HintList] = []
    taken: set[str] = set()
    for source in _SOURCES:
        # Canonical base order before dedup and shuffle: `done` is a set, so
        # async completion order must never leak into the output (§5.1 seeded
        # PRNG determinism).
        names: list[str] = []
        for name in sorted(by_source[source]):
            key = normalize_dedup_key(name)
            if not key or key in blocked_keys or key in taken:
                continue
            taken.add(key)
            names.append(name)
        if not names:
            continue
        random.Random(_shuffle_seed(session_id, names)).shuffle(names)
        hints.append(HintList(source=source, names=names))
    return hints
