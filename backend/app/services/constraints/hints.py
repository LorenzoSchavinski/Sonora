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

from app.catalog.alias_index import ArtistAliasIndex
from app.catalog.deezer_lookup import related_artists
from app.catalog.lastfm_lookup import similar_artists
from app.catalog.mb_lookup import artist_relationships, artist_tag_neighbors
from app.catalog.text_normalize import normalize_dedup_key

from app.services.constraints.lookup_retry import artist_variants, first_hit
from app.services.constraints.model import HintList, ResolvedArtist
from app.services.request_telemetry import HINTS_OFF, RequestRecord, apply_arm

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
    # Name-keyed sources index native-script and romanized spellings as
    # distinct artists, so an empty answer under MB's canonical name is worth
    # one attempt under the planner's original string (see lookup_retry).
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


def _shuffle_seed(session_id: str, names: list[str]) -> int:
    digest = hashlib.sha256("|".join([session_id, *sorted(names)]).encode()).digest()
    return int.from_bytes(digest[:8], "big")


async def gather_hints(
    seeds: list[ResolvedArtist],
    session_id: str,
    blocked_keys: set[str],
    degraded: list[str],
    budget: float = HINT_BUDGET_S,
    record: RequestRecord | None = None,
) -> list[HintList]:
    """Run each eligible source for every resolved seed in parallel, inside the
    budget (the builder passes its remaining deadline, capped at the default).
    MusicBrainz sources require an artist id; name-based sources do not. Timeouts
    and failures yield partial hints plus a `degraded` note.

    `blocked_keys` is the ARTIST-level block set (seed artists ∪ exclusions);
    the track-keyed active blocklist deliberately does not filter hints.
    """
    eligible = [
        (source, seed)
        for seed in seeds
        for source in _SOURCES
        if _source_eligible(source, seed)
    ]
    if not eligible:
        return []
    # §15 arm 3: the fan-out simply does not run. Tested past the eligibility
    # check above, so a request that had no hint source to begin with reports
    # the arm as unapplied instead of claiming an ablation the full pipeline
    # would have matched name for name.
    if apply_arm(record, HINTS_OFF):
        return []
    tasks = [asyncio.create_task(_fetch(source, seed)) for source, seed in eligible]
    done, pending = await asyncio.wait(tasks, timeout=budget)
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        logger.warning(
            "hint fan-out timed out after %.1fs, %d/%d tasks still pending",
            budget, len(pending), len(tasks),
        )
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
    # Cross-script dedup: a source that answers in the other script than the
    # block set (or than an earlier source) must not reintroduce a blocked
    # artist, nor list one artist twice under two spellings.
    #
    # Every hint name across every source is indexed before the first dedup
    # decision, as the batch dedup does (see app/services/dedup.py): the index
    # widens identity only when a romanization names one other key, so it has to
    # see the whole population to know that. Filtering as we indexed would hide
    # the crowd from it, and a Latin spelling listed by an earlier source would
    # suppress two distinct native artists that merely read alike.
    #
    # The block set is a pool rather than a population, so the same names go in
    # as probes: without them one blocked Latin key would suppress every native
    # hint that romanizes to it, not just the one it names.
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
        # async completion order must never leak into the output (§5.1 seeded
        # PRNG determinism).
        names: list[str] = []
        for name in sorted(by_source[source]):
            key = normalize_dedup_key(name)
            if not key or key in blocked or key in taken:
                continue
            # The other-script spelling of this artist, if the index can name
            # exactly one; taking it means an earlier source already listed this
            # artist. Only the spelling actually kept goes into `taken` — a
            # bucket holds two keys, so the peer's own peer is this key.
            peer = hint_keys.peer(key)
            if peer is not None and peer in taken:
                continue
            taken.add(key)
            names.append(name)
        if not names:
            continue
        random.Random(_shuffle_seed(session_id, names)).shuffle(names)
        hints.append(HintList(source=source, names=names))
    if hints:
        logger.debug(
            "hint fan-out resolved %d source(s): %s",
            len(hints), "; ".join(f"{h.source}={h.names}" for h in hints),
        )
    return hints
