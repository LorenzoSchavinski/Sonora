"""Deterministic constraint builder (spec §6): canonicalize seed and exclusion
references via MB, run the §6.1 conflict validator on the canonical forms,
then compose the ConstraintSet per the §5.10 precedence table.

Reads only — the route owns the transaction; nothing here commits.
"""
import asyncio
import json
import logging

from app.catalog.text_normalize import normalize_dedup_key, track_key

from app.services import profile_service
from app.services.constraints.countries import to_alpha2
from app.services.constraints.hints import HINT_BUDGET_S, gather_hints
from app.services.constraints.model import (
    ConflictOverride,
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
    ResolvedArtist,
    ResolvedSong,
)
from app.services.constraints.seed_resolution import (
    gap_fill_lastfm,
    resolve_one_artist,
    resolve_one_song,
)
from app.services.fuzzy_genre import genres_overlap
from app.services.memory_service import MemoryService
from app.services.planner import PlanDecision

logger = logging.getLogger(__name__)

# Whole-builder deadline (spec §14: constraint builder 1.5 s p95). [TUNE]
# Lookups that miss it degrade to bare unresolved names, never raise.
BUILDER_BUDGET_S = 1.5

# Conflict question templates (spec §6.1) — moved from the planner, which no
# longer validates: canonical-aware validation lives here only. English and
# parameterized per OWNER-7; LLM output is what mirrors the user's language.
CONFLICT_ARTIST_EN = (
    "You asked for more music by {artist}, but also asked to exclude that "
    "artist. Could you clarify which you prefer?"
)
CONFLICT_GENRE_EN = (
    "You asked for the genre {genre}, but also asked to exclude it. "
    "Could you clarify which you prefer?"
)


def _key(artist: ResolvedArtist) -> str:
    return normalize_dedup_key(artist.name)


def _keys(artist: ResolvedArtist) -> list[str]:
    return _uniq(
        normalize_dedup_key(name)
        for name in (artist.query, artist.canonical_name)
        if name
    )


def _same_artist(a: ResolvedArtist, b: ResolvedArtist) -> bool:
    """mbid equality when both resolved through MB; else canonical-name key
    equality — canonical_name falls back to the query, so a resolved
    "The Beatles" still collides with an unresolved "Beatles" under partial
    MB degrade (§6.1)."""
    if a.mbid and b.mbid:
        return a.mbid == b.mbid
    return _key(a) == _key(b)


def _uniq(values) -> list[str]:
    return list(dict.fromkeys(values))


def _completed(task: asyncio.Task) -> bool:
    # Resolvers catch their own lookup failures, so a non-completed task here
    # means deadline cancellation (or an escaped surprise) — same fallback.
    return task.done() and not task.cancelled() and task.exception() is None


def _artist_or_bare(task: asyncio.Task, name: str) -> ResolvedArtist:
    if _completed(task):
        return task.result()
    return ResolvedArtist(query=name, resolved=False, canonical_name=name)


def _song_or_bare(task: asyncio.Task, entry: dict) -> ResolvedSong:
    if _completed(task):
        return task.result()
    return ResolvedSong(
        query_artist=entry.get("artist") or None,
        query_title=entry["title"],
        resolved=False,
    )


async def build_constraints(
    decision: PlanDecision, session_id: str, memory: MemoryService
) -> ConstraintSet | ConflictOverride:
    if decision.action != "recommend":
        raise ValueError(
            f"constraint builder requires action=recommend, got {decision.action!r}"
        )
    flags = decision.flags
    degraded: list[str] = []

    # Phase 1 — MB canonicalization, parallel, bounded by the builder deadline.
    # A lookup that misses it degrades to a bare unresolved name (§6.2); §6.1
    # then validates on whatever resolution state exists. Excludes need only a
    # canonical name for comparison, so their Last.fm gap-fill is skipped.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BUILDER_BUDGET_S

    exclude_tasks = [
        asyncio.create_task(resolve_one_artist(name, degraded, gap_fill=False))
        for name in flags.exclude_artists
    ]
    focus_task: asyncio.Task | None = None
    seed_tasks: list[asyncio.Task] = []
    song_tasks: list[asyncio.Task] = []
    if flags.more_by_artist:
        # §5.10: more_by_artist wins — similar_to_* resolution skipped entirely.
        focus_task = asyncio.create_task(resolve_one_artist(flags.more_by_artist, degraded))
    else:
        seed_tasks = [
            asyncio.create_task(resolve_one_artist(name, degraded))
            for name in flags.similar_to_artists
        ]
        song_tasks = [
            asyncio.create_task(resolve_one_song(entry, degraded))
            for entry in flags.similar_to_songs
        ]

    phase1 = [t for t in (*exclude_tasks, focus_task, *seed_tasks, *song_tasks) if t]
    if phase1:
        _, pending = await asyncio.wait(phase1, timeout=BUILDER_BUDGET_S)
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            degraded.append("builder_timeout")

    excludes = [
        _artist_or_bare(task, name)
        for task, name in zip(exclude_tasks, flags.exclude_artists)
    ]
    for artist in excludes:
        if not artist.resolved:
            degraded.append(f"exclude_unresolved:{artist.query}")

    focus: ResolvedArtist | None = None
    seed_artists: list[ResolvedArtist] = []
    seed_songs: list[ResolvedSong] = []
    if focus_task is not None:
        focus = _artist_or_bare(focus_task, flags.more_by_artist)
        if not focus.resolved:
            degraded.append(f"seed_unresolved:{focus.query}")
        if any(_same_artist(focus, ex) for ex in excludes):
            return ConflictOverride(
                followup_question=CONFLICT_ARTIST_EN.format(artist=flags.more_by_artist),
                reason="artist_conflict",
            )
    else:
        seed_artists = [
            _artist_or_bare(task, name)
            for task, name in zip(seed_tasks, flags.similar_to_artists)
        ]
        seed_songs = [
            _song_or_bare(task, entry)
            for task, entry in zip(song_tasks, flags.similar_to_songs)
        ]
        for seed in seed_artists:
            if not seed.resolved:
                degraded.append(f"seed_unresolved:{seed.query}")
        for song in seed_songs:
            if not song.resolved:
                degraded.append(f"seed_unresolved:{song.query_title}")

    for genre in flags.genres_wanted.values:
        for excluded in flags.exclude_genres:
            if genres_overlap(genre, excluded):
                return ConflictOverride(
                    followup_question=CONFLICT_GENRE_EN.format(genre=genre),
                    reason="genre_conflict",
                )

    # A seed also excluded is NOT a conflict: exclusion wins, the seed leaves
    # the grounding (§5.10); its name stays blocked via the exclusion entry.
    kept_seeds = [
        seed for seed in seed_artists
        if not any(_same_artist(seed, ex) for ex in excludes)
    ]

    codes: list[str] = []
    for value in flags.countries.values:
        code = to_alpha2(value)
        if code is None:
            logger.info("countries: %r unmappable, dropped", value)
            degraded.append(f"country_dropped:{value}")
        elif code not in codes:
            codes.append(code)

    # Seed-SONG artists are deliberately absent: only seed ARTISTS and
    # exclusions block (§5.2, OWNER-2). Seed folding never runs on the
    # more_by_artist branch (§5.10).
    artist_blocks = set(_uniq(key for artist in excludes for key in _keys(artist)))
    if focus is None:
        artist_blocks.update(_key(seed) for seed in kept_seeds)

    # §5.2: the seed song itself is hard-excluded. An unresolved title-only
    # seed has no artist to key on, so it simply cannot be blocked — visible
    # in `degraded` rather than silently unenforced.
    track_blocks: set[tuple[str, str]] = set()
    for song in seed_songs:
        artist = song.artist_name or song.query_artist
        if artist:
            track_blocks.add(track_key(artist, song.canonical_title or song.query_title))
        else:
            degraded.append(f"seed_song_unblockable:{song.query_title}")

    gates = Gates(
        artist_blocks=artist_blocks,
        track_blocks=track_blocks,
        focus_artist=focus,
        exclude_genres=list(flags.exclude_genres),
        # Exclusive-with-empty-values is invalid at parse time (§3.1); mirror
        # the country_gate guard here as defense in depth — an empty exclusive
        # gate would block everything.
        genre_gate=(
            list(flags.genres_wanted.values)
            if (flags.genres_wanted.exclusive and flags.genres_wanted.values)
            else None
        ),
        # All country values unmappable → the flag degrades to inactive, same
        # as §3.1's exclusive-with-empty-values rule; an empty exclusive gate
        # would block everything.
        country_gate=codes if (flags.countries.exclusive and codes) else None,
    )

    # Phase 2 — parallel external fan-out: hints plus Last.fm gap-fill (§5.2
    # track tags, §5.1 bios), each side bounded by what remains of the builder
    # deadline. The profile read uses the same fan-out and only supplies the
    # existing profile-dependent ranker and proposer directives.
    budget = min(HINT_BUDGET_S, max(deadline - loop.time(), 0.0))
    profile_task = asyncio.create_task(
        profile_service.get_profile(memory.db, session_id)
    )
    hints = []
    if focus is None:
        hints, _, profile = await asyncio.gather(
            gather_hints(kept_seeds, session_id, artist_blocks, degraded, budget=budget),
            gap_fill_lastfm(kept_seeds, seed_songs, degraded, budget=budget),
            profile_task,
        )
    else:
        # The focus artist's bio feeds the responder context (§5.3).
        _, profile = await asyncio.gather(
            gap_fill_lastfm([focus], [], degraded, budget=budget),
            profile_task,
        )
    grounding = GroundingContext(
        seed_artists=kept_seeds, seed_songs=seed_songs, hints=hints
    )

    # §5.10 target precedence: genres_wanted > song tags > artist genres.
    if flags.genres_wanted.values:
        target_genres = list(flags.genres_wanted.values)
    elif any(song.tag_vector for song in seed_songs):
        target_genres = _uniq(tag for song in seed_songs for tag in song.tag_vector)
    else:
        target_genres = _uniq(
            g for seed in kept_seeds for g in [*seed.genres, *seed.tags]
        )

    profile_features: dict = {}
    if profile is not None:
        try:
            parsed_features = json.loads(profile.taste_features or "{}")
        except (TypeError, ValueError):
            parsed_features = {}
        if isinstance(parsed_features, dict):
            profile_features = parsed_features

    raw_profile_genres = profile_features.get("genres", [])
    profile_genres = (
        [genre.strip().lower() for genre in raw_profile_genres
         if isinstance(genre, str) and genre.strip()]
        if isinstance(raw_profile_genres, list)
        else []
    )
    raw_profile_core_artists = profile_features.get("artists_core", [])
    profile_core_artists = (
        [artist.strip() for artist in raw_profile_core_artists
         if isinstance(artist, str) and artist.strip()]
        if isinstance(raw_profile_core_artists, list)
        else []
    )
    core_keys = _uniq(
        key
        for artist in profile_core_artists
        for key in [normalize_dedup_key(artist)]
        if key
    )
    profile_neutral = not profile_genres and not profile_core_artists
    # Both exposure maps are read once per turn here and travel in
    # RankerContext; the §5.9 fresh guard reuses the artist map. Sequential,
    # not gathered: one AsyncSession cannot serve concurrent queries.
    artist_exposure = await memory.artist_exposure(session_id)
    genre_exposure = await memory.genre_exposure(session_id)

    novelty = (
        flags.wants_novelty and focus is None and not profile_neutral
    )  # §5.8: no-op with an empty profile; §5.10: disabled on more_by
    ranker = RankerDirectives(
        target_genres=target_genres,
        target_countries=codes,
        novelty=novelty,
        # §5.9 guard: without exposure records fresh is proposer-instruction-only.
        # "Records" means ANY exposure map, not just artist.
        fresh=flags.wants_fresh and bool(artist_exposure or genre_exposure),
        exclusive_genres=flags.genres_wanted.exclusive,
        exclusive_countries=flags.countries.exclusive and bool(codes),
        exclude_genres_active=bool(flags.exclude_genres),
        profile_neutral=profile_neutral,
    )
    ranker_context = RankerContext(
        profile_genres=profile_genres,
        core_artist_keys=set(core_keys),
        artist_exposure=artist_exposure,
        genre_exposure=genre_exposure,
        genres_wanted_active=bool(flags.genres_wanted.values),
    )

    # §5.1: profile-grounded only when every seed is unresolved AND nothing
    # else grounds the request — active genre/country targets mean the
    # proposer is NOT profile-only. (more_by_artist never reaches here with
    # seeds: the focus branch skips seed resolution entirely.)
    all_seeds_unresolved = bool(seed_artists or seed_songs) and not any(
        s.resolved for s in [*seed_artists, *seed_songs]
    )
    proposer = ProposerDirectives(
        active_blocklist=await memory.active_blocklist(session_id),
        profile_grounded_only=all_seeds_unresolved
        and not flags.genres_wanted.values
        and not flags.countries.values,
        novelty_instruction=novelty,
        fresh_instruction=flags.wants_fresh,
        avoid_profile_genres=(
            _uniq(profile_genres)
            if novelty
            else []
        ),
        # Display names: the proposer prompt renders these verbatim for the
        # LLM. Hard enforcement stays with the normalized core_artist_keys.
        avoid_core_artists=_uniq(profile_core_artists) if novelty else [],
    )

    return ConstraintSet(
        grounding=grounding,
        gates=gates,
        ranker=ranker,
        ranker_context=ranker_context,
        proposer=proposer,
        degraded=degraded,
    )
