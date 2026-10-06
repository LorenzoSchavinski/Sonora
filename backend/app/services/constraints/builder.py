"""Canonicalizes seeds and exclusions via MB, checks conflicts on the canonical
forms and composes the ConstraintSet. Reads only; the route owns the transaction."""
import asyncio
import logging
from dataclasses import dataclass

from app.catalog.text_normalize import (
    loose_equal,
    normalize_dedup_key,
    opposite_scripts,
    track_key,
)
from app.llm.prompts.taste_vocab import canonical_taste_term
from app.models.profile import UserProfile

from app.services.constraints.countries import to_alpha2
from app.services.constraints.hints import gather_hints
from app.services.constraints.model import (
    BUILDER_TIMEOUT,
    ConflictOverride,
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
    ResolvedArtist,
    ResolvedSong,
    ResponderDirectives,
    avoid_artist_index,
)
from app.services.constraints.seed_resolution import (
    gap_fill_bio,
    resolve_one_artist,
    resolve_one_song,
)
from app.services.fuzzy_genre import genres_overlap
from app.services.genre_tags import clean_tags
from app.services.memory_service import MemoryService
from app.services.planner import PlanDecision, PlanFlags
from app.services.profile_service import stored_features
from app.services.proposal_history import recent_changes
from app.services.reply_text import text
from app.services.request_telemetry import RequestRecord, substage

logger = logging.getLogger(__name__)

# Bounds every fan-out this stage runs; per-query timeouts don't catch a stuck
# pool acquire. A hang guard, far above any plausible round trip, not a budget.
_HANG_GUARD_S = 30.0


@dataclass(frozen=True)
class _DegradationFact:
    """One typed lookup outcome, kept separate until the fan-out is joined."""
    tag: str


def _ordered_degradation(*sources: list[str]) -> list[str]:
    facts = [
        _DegradationFact(tag)
        for source in sources
        for tag in source
    ]
    return [fact.tag for fact in sorted(facts, key=lambda fact: fact.tag)]


def _key(artist: ResolvedArtist) -> str:
    return normalize_dedup_key(artist.name)


def _keys(artist: ResolvedArtist) -> list[str]:
    return _uniq(
        normalize_dedup_key(name)
        for name in (artist.query, artist.canonical_name)
        if name
    )


def song_block_keys(song: ResolvedSong) -> list[tuple[str, str]]:
    """Exclusion keys for one seed song: MB's canonical pair plus the planner's,
    since the alias path may decline a contested romanization."""
    artist = song.artist_name or song.query_artist
    if not artist:
        return []
    keys = [track_key(artist, song.canonical_title or song.query_title)]
    if song.query_artist:
        keys.append(track_key(song.query_artist, song.query_title))
    return _uniq(keys)


def _same_artist(a: ResolvedArtist, b: ResolvedArtist) -> bool:
    """mbid equality when both resolved through MB, else canonical-name keys. The
    cross-script fallback demands opposite scripts as proof of partial degrade."""
    if a.mbid and b.mbid:
        return a.mbid == b.mbid
    if _key(a) == _key(b):
        return True
    return opposite_scripts(a.name, b.name) and loose_equal(a.name, b.name)


def _uniq(values) -> list[str]:
    return list(dict.fromkeys(values))


def _clean_list(raw) -> list[str]:
    """One persisted taste_features list: strings only, stripped, blanks
    dropped; any other shape degrades to empty."""
    if not isinstance(raw, list):
        return []
    return [value.strip() for value in raw if isinstance(value, str) and value.strip()]


def _clean_vocab_list(raw) -> list[str]:
    """Vocabulary terms in their canonical spelling, as the ranker and prompts read them."""
    return [
        canonical_taste_term(value.strip())
        for value in raw
        if isinstance(value, str) and value.strip()
    ] if isinstance(raw, list) else []


def _taste_features(profile) -> dict:
    return {} if profile is None else stored_features(profile.taste_features)


def _requested_avoid(flags: PlanFlags, avoid: list[str]) -> tuple[str, ...]:
    """Every avoid term, in profile order, the request asks for: a wanted genre
    overlapping it, or a requested artist it names, matched as the avoid gate matches."""
    # more_by_artist wins over similar_to_artists, so only the active one is checked.
    artists = [flags.more_by_artist] if flags.more_by_artist else flags.similar_to_artists
    index = avoid_artist_index(avoid, probes=artists)
    artist_keys = {index.canonical(name) for name in artists} - {""}
    return tuple(
        term for term in avoid
        if any(genres_overlap(genre, term) for genre in flags.genres_wanted.values)
        or normalize_dedup_key(term) in artist_keys
    )


def _named(terms: list[str], language: str) -> str:
    """The terms as one phrase in the listener's language, e.g. "pagode e axé"."""
    if len(terms) == 1:
        return terms[0]
    return text("term_list", language).format(rest=", ".join(terms[:-1]), last=terms[-1])


def _completed(task: asyncio.Task) -> bool:
    # Resolvers catch their own lookup failures, so anything unfinished here is
    # hang-guard cancellation or an escaped surprise — same fallback either way.
    return task.done() and not task.cancelled() and task.exception() is None


# Both bare fallbacks set lookup_failed: the lookup raised or hung past the guard,
# so downstream must not report it as "not found in our music database".
def _artist_or_bare(task: asyncio.Task, name: str) -> ResolvedArtist:
    if _completed(task):
        return task.result()
    return ResolvedArtist(
        query=name, resolved=False, canonical_name=name, lookup_failed=True
    )


def _song_or_bare(task: asyncio.Task, entry: dict) -> ResolvedSong:
    if _completed(task):
        return task.result()
    return ResolvedSong(
        query_artist=entry.get("artist") or None,
        query_title=entry["title"],
        resolved=False,
        lookup_failed=True,
    )


async def _timed_bio(
    artists: list[ResolvedArtist],
    songs: list[ResolvedSong],
    degraded: list[str],
    record: RequestRecord | None,
) -> None:
    """gap_fill_bio, timed apart: it dominates the phase it runs inside, and a
    combined number would hide which half spent the time."""
    with substage(record, "constraint_builder", "bio"):
        await gap_fill_bio(artists, songs, degraded, hang_guard_s=_HANG_GUARD_S)


async def build_constraints(
    decision: PlanDecision,
    profile_id: int,
    memory: MemoryService,
    record: RequestRecord | None = None,
    *,
    language: str = "en",
    lifted_avoid: frozenset[str] = frozenset(),
) -> ConstraintSet | ConflictOverride:
    if decision.action != "recommend":
        raise ValueError(
            f"constraint builder requires action=recommend, got {decision.action!r}"
        )
    flags = decision.flags
    degraded: list[str] = []

    # Local read before any external call: a genre or artist the profile avoids
    # ends the turn with one question naming each, and the confirming turn lifts them all.
    profile_features = _taste_features(await memory.db.get(UserProfile, profile_id))
    stored_avoid = _clean_list(profile_features.get("avoid"))
    profile_avoid = [term for term in stored_avoid if term not in lifted_avoid]
    avoid_terms = _requested_avoid(flags, profile_avoid)
    if avoid_terms:
        return ConflictOverride(
            followup_question=text("conflict_avoid", language).format(
                terms=_named(list(avoid_terms), language)
            ),
            reason="avoid_conflict",
            avoid_terms=avoid_terms,
        )

    # Phase 1 — MB canonicalization in parallel under the hang guard. Excludes need
    # only a canonical name to compare on, so their Last.fm gap-fill is skipped.
    exclude_degraded = [[] for _ in flags.exclude_artists]
    exclude_tasks = [
        asyncio.create_task(resolve_one_artist(name, facts, gap_fill=False))
        for name, facts in zip(flags.exclude_artists, exclude_degraded)
    ]
    focus_task: asyncio.Task | None = None
    focus_degraded: list[str] = []
    seed_tasks: list[asyncio.Task] = []
    seed_degraded: list[list[str]] = []
    song_tasks: list[asyncio.Task] = []
    song_degraded: list[list[str]] = []
    if flags.more_by_artist:
        # more_by_artist wins: similar_to_* resolution is skipped entirely.
        focus_task = asyncio.create_task(
            resolve_one_artist(flags.more_by_artist, focus_degraded)
        )
    else:
        seed_degraded = [[] for _ in flags.similar_to_artists]
        seed_tasks = [
            asyncio.create_task(resolve_one_artist(name, facts))
            for name, facts in zip(flags.similar_to_artists, seed_degraded)
        ]
        song_degraded = [[] for _ in flags.similar_to_songs]
        song_tasks = [
            asyncio.create_task(resolve_one_song(entry, facts))
            for entry, facts in zip(flags.similar_to_songs, song_degraded)
        ]

    phase1 = [t for t in (*exclude_tasks, focus_task, *seed_tasks, *song_tasks) if t]
    if phase1:
        with substage(record, "constraint_builder", "phase1"):
            _, pending = await asyncio.wait(phase1, timeout=_HANG_GUARD_S)
            if pending:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                logger.warning(
                    "builder phase1 MB resolution hung past %.1fs, %d/%d tasks still pending",
                    _HANG_GUARD_S, len(pending), len(phase1),
                )
                degraded.append(BUILDER_TIMEOUT)
    degraded.extend(
        tag
        for facts in [*exclude_degraded, focus_degraded, *seed_degraded, *song_degraded]
        for tag in facts
    )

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
                followup_question=text("conflict_artist", language).format(
                    artist=flags.more_by_artist
                ),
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
                    followup_question=text("conflict_genre", language).format(genre=genre),
                    reason="genre_conflict",
                )

    # A seed also excluded is NOT a conflict: exclusion wins and the seed leaves
    # the grounding; its name stays blocked via the exclusion entry.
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

    # Seed-SONG artists deliberately don't block; only seed artists and exclusions
    # do, under both spellings since the alias index fails open when contested.
    artist_blocks = {key for artist in excludes for key in _keys(artist)}
    if focus is None:
        artist_blocks.update(key for seed in kept_seeds for key in _keys(seed))

    # The seed song itself is hard-excluded. A title-only seed has no artist to
    # key on, so it lands in `degraded` rather than being silently unenforced.
    track_blocks: set[tuple[str, str]] = set()
    for song in seed_songs:
        keys = song_block_keys(song)
        if keys:
            track_blocks.update(keys)
        else:
            degraded.append(f"seed_song_unblockable:{song.query_title}")

    # Phase 2 — parallel external fan-out under the same hang guard: hints, bio and
    # track-tag gap-fill.
    hints = []
    hint_degraded: list[str] = []
    bio_degraded: list[str] = []
    with substage(record, "constraint_builder", "phase2"):
        if focus is None:
            hints, _ = await asyncio.gather(
                gather_hints(
                    kept_seeds, profile_id, artist_blocks, hint_degraded,
                    hang_guard_s=_HANG_GUARD_S,
                ),
                _timed_bio(kept_seeds, seed_songs, bio_degraded, record),
            )
        else:
            # The focus artist's background feeds the responder context.
            await _timed_bio([focus], [], bio_degraded, record)
    degraded.extend([*hint_degraded, *bio_degraded])
    grounding = GroundingContext(
        seed_artists=kept_seeds, seed_songs=seed_songs, hints=hints
    )

    # Target precedence: genres_wanted > song tags > artist genres.
    if flags.genres_wanted.values:
        target_genres = list(flags.genres_wanted.values)
    else:
        target_genres = _uniq(
            g for song in seed_songs for g in clean_tags(song.tag_vector, song.artist_name)
        ) or _uniq(
            g
            for seed in kept_seeds
            for g in clean_tags([*seed.genres, *seed.tags], seed.name)
        )

    profile_genres = _clean_vocab_list(profile_features.get("genres"))
    profile_core_artists = _clean_list(profile_features.get("artists_core"))
    profile_instruments = _clean_vocab_list(profile_features.get("instruments"))
    raw_brief = profile_features.get("recommendation_brief")
    profile_brief = raw_brief.strip() if isinstance(raw_brief, str) else ""
    core_keys = _uniq(
        key
        for artist in profile_core_artists
        for key in [normalize_dedup_key(artist)]
        if key
    )
    empty_profile = not profile_genres and not profile_core_artists

    gates = Gates(
        artist_blocks=artist_blocks,
        track_blocks=track_blocks,
        focus_artist=focus,
        exclude_genres=list(flags.exclude_genres),
        # Defense in depth over the parse-time rule: an empty exclusive gate
        # would block everything.
        genre_gate=(
            list(flags.genres_wanted.values)
            if (flags.genres_wanted.exclusive and flags.genres_wanted.values)
            else None
        ),
        # All country values unmappable → the flag degrades to inactive rather
        # than gating on nothing.
        country_gate=codes if (flags.countries.exclusive and codes) else None,
        # Durable rejections, enforced on every branch like a per-turn exclusion.
        avoid=profile_avoid,
    )
    # All three maps are read once per turn and travel in RankerContext.
    # Sequential, not gathered: one AsyncSession cannot serve concurrent queries.
    artist_exposure = await memory.artist_exposure(profile_id)
    genre_exposure = await memory.genre_exposure(profile_id)
    artist_sentiments = await memory.artist_sentiments(profile_id)

    # Two decisions, two names: more_by kills novelty outright, while an empty
    # profile only drops the scoring mechanisms and leaves the framing standing.
    novelty_framing = flags.wants_novelty and focus is None
    novelty = novelty_framing and not empty_profile
    ranker = RankerDirectives(
        target_genres=target_genres,
        target_countries=codes,
        novelty=novelty,
        # Without exposure records of either kind, fresh is instruction-only.
        fresh=flags.wants_fresh and bool(artist_exposure or genre_exposure),
        exclusive_genres=flags.genres_wanted.exclusive,
        exclusive_countries=flags.countries.exclusive and bool(codes),
        exclude_genres_active=bool(flags.exclude_genres),
    )
    ranker_context = RankerContext(
        profile_genres=profile_genres,
        core_artist_keys=set(core_keys),
        artist_exposure=artist_exposure,
        genre_exposure=genre_exposure,
        artist_sentiments=artist_sentiments,
        genres_wanted_active=bool(flags.genres_wanted.values),
    )

    # Profile-grounded only when every seed is confirmed missing AND nothing else
    # grounds the request. A failed lookup proves nothing, so its seed still leads.
    all_seeds_missing = bool(seed_artists or seed_songs) and not any(
        s.resolved or s.lookup_failed for s in [*seed_artists, *seed_songs]
    )

    has_taste = not empty_profile or bool(profile_instruments) or bool(profile_brief)
    # Taste is a secondary steer on every turn; novelty inverts it into departure lists.
    profile_background = has_taste and not novelty and focus is None
    # Changes skip avoid adds the profile holds: the hard avoid line states the
    # unlifted ones, and a lifted term must read as avoided nowhere this turn.
    changes = (
        await recent_changes(memory.db, profile_id, stored_avoid)
        if has_taste
        else []
    )
    proposer = ProposerDirectives(
        active_blocklist=await memory.active_blocklist(profile_id),
        profile_grounded_only=all_seeds_missing
        and not flags.genres_wanted.values
        and not flags.countries.values,
        fresh_instruction=flags.wants_fresh,
        novelty_profile_genres=_uniq(profile_genres) if novelty else [],
        # Display names, rendered verbatim in the prompt; hard enforcement stays
        # with the normalized core_artist_keys.
        avoid_core_artists=_uniq(profile_core_artists) if novelty else [],
        profile_brief=profile_brief if profile_background else "",
        profile_genres=_uniq(profile_genres) if profile_background else [],
        profile_core_artists=(
            _uniq(profile_core_artists) if profile_background else []
        ),
        profile_instruments=_uniq(profile_instruments) if profile_background else [],
        recent_changes=changes if profile_background else [],
    )

    # The reply writer gets the taste whenever there is one, unlike the proposer's
    # copy above — novelty included, where it is what the picks depart from.
    responder = ResponderDirectives(
        profile_brief=profile_brief,
        profile_genres=_uniq(profile_genres),
        profile_core_artists=_uniq(profile_core_artists),
        profile_avoid=profile_avoid,
        recent_changes=changes,
    )

    return ConstraintSet(
        grounding=grounding,
        gates=gates,
        ranker=ranker,
        ranker_context=ranker_context,
        proposer=proposer,
        responder=responder,
        novelty_framing=novelty_framing,
        degraded=_ordered_degradation(degraded),
    )
