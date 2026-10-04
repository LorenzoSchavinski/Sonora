"""Related-artist hint fan-out for seed grounding.

Low-trust context, never candidates. Each list is shuffled with a seeded PRNG so
only membership survives.
"""
import asyncio
import hashlib
import logging
import random

from app.catalog.alias_index import ArtistAliasIndex
from app.catalog.deezer_lookup import related_artists
from app.catalog.lastfm_lookup import similar_artists
from app.catalog.mb_lookup import artist_relationships, artist_tag_neighbors
from app.catalog.text_normalize import normalize_dedup_key

from app.services.constraints.lookup_retry import artist_variants, first_hit
from app.services.constraints.model import BUILDER_TIMEOUT, HintList, ResolvedArtist
from app.services.request_telemetry import HINTS_OFF, RequestRecord, apply_arm

logger = logging.getLogger(__name__)

# Fixed order: cross-source dedup keeps a name in the first source listing it.
_SOURCES = ("mb_tag_neighbors", "mb_relationships", "lastfm_similar", "deezer_related")


async def _fetch(source: str, seed: ResolvedArtist) -> tuple[str, list[str]]:
    if source == "mb_tag_neighbors":
        rows = await artist_tag_neighbors(seed.artist_id)
        return source, [row["name"] for row in rows]
    if source == "mb_relationships":
        return source, await artist_relationships(seed.artist_id)
    # Name-keyed sources index native and romanized spellings as distinct
    # artists, so an empty answer earns one retry under the planner's string.
    names = artist_variants(seed)
    if source == "lastfm_similar":
        return source, await first_hit(similar_artists, names) or []
    return source, await first_hit(related_artists, names) or []


def _source_eligible(source: str, seed: ResolvedArtist) -> bool:
    if not seed.resolved:
        return False
    if source in ("mb_tag_neighbors", "mb_relationships"):
        return seed.artist_id is not None
    return bool(seed.name)


def _shuffle_seed(profile_id: int, names: list[str]) -> int:
    digest = hashlib.sha256("|".join([str(profile_id), *sorted(names)]).encode()).digest()
    return int.from_bytes(digest[:8], "big")


async def gather_hints(
    seeds: list[ResolvedArtist],
    profile_id: int,
    blocked_keys: set[str],
    degraded: list[str],
    *,
    hang_guard_s: float,
    record: RequestRecord | None = None,
) -> list[HintList]:
    """Run each eligible source for every resolved seed in parallel under the
    caller's hang guard; a failed source yields partial hints and a `degraded` note."""
    eligible = [
        (source, seed)
        for seed in seeds
        for source in _SOURCES
        if _source_eligible(source, seed)
    ]
    if not eligible:
        return []
    # Tested past the eligibility check, so a request with no hint source to
    # begin with reports the arm unapplied instead of claiming an ablation.
    if apply_arm(record, HINTS_OFF):
        return []
    tasks = [asyncio.create_task(_fetch(source, seed)) for source, seed in eligible]
    done, pending = await asyncio.wait(tasks, timeout=hang_guard_s)
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        logger.warning(
            "hint fan-out hung past %.1fs, %d/%d tasks still pending",
            hang_guard_s, len(pending), len(tasks),
        )
        # Once for the fan-out, not once per stalled source: the funnel counts
        # occurrences, and how many sources hung is the log's business.
        degraded.append(BUILDER_TIMEOUT)

    by_source: dict[str, list[str]] = {source: [] for source in _SOURCES}
    for task in done:
        if task.exception() is not None:
            logger.warning("hint fetch failed: %s", task.exception())
            degraded.append("hint_failed")
            continue
        source, names = task.result()
        by_source[source].extend(names)

    hints: list[HintList] = []
    # Cross-script dedup: a source answering in the other script must not
    # reintroduce a blocked artist or list one twice.
    all_hint_keys = [
        key
        for source_names in by_source.values()
        for key in (normalize_dedup_key(name) for name in source_names)
        if key
    ]
    blocked = ArtistAliasIndex(blocked_keys, probes=all_hint_keys)
    hint_keys = ArtistAliasIndex(all_hint_keys)
    taken: set[str] = set()
    for source in _SOURCES:
        # Canonical base order before dedup and shuffle: `done` is a set, so
        # completion order must never leak into the output.
        names: list[str] = []
        for name in sorted(by_source[source]):
            key = normalize_dedup_key(name)
            if not key or key in blocked or key in taken:
                continue
            # The other-script spelling, when the index can name exactly one:
            # already taken means an earlier source listed this artist.
            peer = hint_keys.peer(key)
            if peer is not None and peer in taken:
                continue
            taken.add(key)
            names.append(name)
        if not names:
            continue
        random.Random(_shuffle_seed(profile_id, names)).shuffle(names)
        hints.append(HintList(source=source, names=names))
    if hints:
        logger.debug(
            "hint fan-out resolved %d source(s): %s",
            len(hints), "; ".join(f"{h.source}={h.names}" for h in hints),
        )
    return hints
