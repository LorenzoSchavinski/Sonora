from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence, Set as AbstractSet
from dataclasses import dataclass, field
from typing import Literal

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import (
    CandidateTrack,
    ProviderFieldError,
    bounded_source_id,
    bounded_url,
)
from app.catalog.search.deezer_search import search_deezer
from app.catalog.search.itunes_search import search_itunes
from app.catalog.search.spotify_search import search_spotify
from app.catalog.search.youtube_search import search_youtube
from app.catalog.text_normalize import (
    canonical_title,
    loose_equal as _loose_equal,
    normalize_dedup_key,
    opposite_scripts as _opposite_scripts,
    primary_credit,
    track_key,
)
from app.services.proposer import ProposedTrack
from app.services.request_telemetry import RequestRecord, substage

logger = logging.getLogger(__name__)

SearchAdapter = Callable[[str, int], Awaitable[list[CandidateTrack]]]


@dataclass
class VerificationCounts:
    strict_resolved: int = 0
    ambiguous: int = 0
    hallucinated: int = 0
    mixed_failure: int = 0
    dropped_no_preview: int = 0
    dropped_invalid_source_id: int = 0
    search_error: int = 0
    provider_parse_error: int = 0
    total_failure: int = 0
    # Proposals that searched a narrower catalog than intended; search_itunes
    # swallows the hint failure, so no counter above can show it.
    itunes_storefront_failed: int = 0

    def count_itunes_storefront_failure(self) -> None:
        """Callback handed to the storefront-bound iTunes adapter."""
        self.itunes_storefront_failed += 1


@dataclass
class VerificationBatch:
    candidates: list[CandidateTrack]
    counts: VerificationCounts
    # Which tier won each strict-resolved proposal; resolution evidence only,
    # so the playability drops that follow do not subtract from it.
    resolved_tiers: dict[str, int] = field(default_factory=dict)


_SEARCH_ADAPTERS: dict[str, SearchAdapter] = {
    "deezer": search_deezer,
    "itunes": search_itunes,
    "youtube": search_youtube,
    "spotify": search_spotify,
}

# Proposals searched at once; each fans out to every adapter, so outbound width
# is this times the provider count.
_VERIFY_CONCURRENCY = 10

# Rows kept per provider for the lost-proposal diagnostic.
_DEBUG_ROWS_PER_PROVIDER = 3

# Deezer first: iTunes search API caps around 20 calls/min per IP, Deezer allows far more.
_PREVIEW_BORROW_ORDER = ("deezer", "itunes")

_METADATA_FIELDS = (
    "album",
    "cover_url",
    "preview_url",
    "external_url",
    "duration_ms",
    "itunes_broad_genre",
    "itunes_genres",
    "spotify_track_id",
    "spotify_artist_ids",
    "spotify_popularity",
    "youtube_video_id",
    "youtube_artist_id",
    "youtube_album_id",
    "deezer_track_id",
    "deezer_artist_id",
    "deezer_album_id",
    "release_date",
    "country",
    "bpm",
    "genres",
    "styles",
    "tags",
    "instruments",
)

# Match tiers, best to worst: exact, loose (cross-script), then prefix (a longer
# candidate title starting with the proposal).
_TIER_EXACT = 0
_TIER_LOOSE = 1
_TIER_PREFIX = 2
_TIER_NONE = 3  # rejected candidate; tier value unused since accepted=False

_TIER_NAMES = {_TIER_EXACT: "exact", _TIER_LOOSE: "loose", _TIER_PREFIX: "prefix"}

# Title abbreviation equivalences, applied before the equality check so "Ver."
# and "Version" compare equal.
_TITLE_FOLD = {
    "ver.": "version",
    "vol.": "volume",
    "pt.": "part",
}
_TITLE_FOLD_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(key) for key in _TITLE_FOLD) + r")",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Match:
    candidate: CandidateTrack
    tier: int
    provider_index: int
    # Matched by dedup-key equality rather than only through the romanized
    # alias, where two different native artists can collide on one romanization.
    artist_exact: bool = False


@dataclass(frozen=True)
class _SearchResult:
    matches: list[_Match]
    found_results: bool
    healthy_responses: int
    failed_responses: int
    parse_failed_responses: int
    # First rows per healthy provider, for the lost-proposal diagnostic.
    top_rows: tuple[tuple[str, str, str], ...] = ()

    @property
    def outcome(self) -> Literal[
        "strict_success", "healthy_empty", "mixed_failure", "total_failure", "ambiguous"
    ]:
        failed = bool(self.failed_responses or self.parse_failed_responses)
        if failed and not self.healthy_responses:
            return "total_failure"
        # A failed provider only matters when the healthy ones returned nothing.
        if self.matches:
            return "strict_success"
        if self.found_results:
            return "ambiguous"
        return "mixed_failure" if failed else "healthy_empty"


def _ordered_adapters(
    provider_order: Sequence[str],
    storefront_country: str | None,
    on_storefront_failure: Callable[[], None],
) -> list[tuple[str, SearchAdapter]]:
    adapters: list[tuple[str, SearchAdapter]] = []
    for raw_name in provider_order:
        name = raw_name.strip().lower()
        adapter = _SEARCH_ADAPTERS.get(name)
        if adapter is None:
            continue
        if name == "itunes" and storefront_country:
            adapter = _itunes_with_storefront(
                adapter, storefront_country, on_storefront_failure
            )
        adapters.append((name, adapter))
    return adapters


def _itunes_with_storefront(
    adapter: Callable[..., Awaitable[list[CandidateTrack]]],
    country: str,
    on_failure: Callable[[], None],
) -> SearchAdapter:
    """Bind the storefront hint onto the iTunes adapter, the one provider that
    partitions its index that way. `on_failure` fires on a dead hint."""

    async def search(query: str, per_name_limit: int) -> list[CandidateTrack]:
        return await adapter(
            query, per_name_limit, country=country, on_hint_failure=on_failure
        )

    return search


def _normalize_transport_fields(candidate: CandidateTrack) -> None:
    candidate.source_id = bounded_source_id(candidate.source_id)
    candidate.preview_url = bounded_url(candidate.preview_url)
    candidate.external_url = bounded_url(candidate.external_url)


def _has_value(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return bool(value)


def _candidate_artist(candidate: CandidateTrack) -> str:
    selected_artist = (
        candidate.primary_artist
        if candidate.primary_artist is not None and candidate.primary_artist.strip()
        else candidate.artist
    )
    return primary_credit(selected_artist)


def _metadata_completeness(candidate: CandidateTrack) -> int:
    return sum(
        _has_value(getattr(candidate, field_name))
        for field_name in _METADATA_FIELDS
    )


def _borrow_preview(
    winner: CandidateTrack,
    rows: Sequence[_Match],
    fold_keys: AbstractSet[tuple[str, str]],
) -> None:
    """Fill the winner's missing preview from a losing row for the SAME track.
    Callers pass every PRE-FOLD key, or the native-script sibling is filtered out."""
    if _has_value(winner.preview_url):
        return
    same_track = set(fold_keys) | {track_key(winner.artist, winner.title)}
    donors = [
        match.candidate
        for match in rows
        if match.candidate is not winner
        and _has_value(match.candidate.preview_url)
        and track_key(_candidate_artist(match.candidate), match.candidate.title)
        in same_track
    ]
    if not donors:
        return

    def borrow_rank(candidate: CandidateTrack) -> int:
        if candidate.source in _PREVIEW_BORROW_ORDER:
            return _PREVIEW_BORROW_ORDER.index(candidate.source)
        return len(_PREVIEW_BORROW_ORDER)

    winner.preview_url = min(donors, key=borrow_rank).preview_url


def _relink_preferred(
    winner: CandidateTrack,
    rows: Sequence[_Match],
    fold_keys: AbstractSet[tuple[str, str]],
    preferred: str | None,
) -> None:
    """Point the winner at the preferred provider's row for the SAME track; the
    winner keeps its metadata and clip, so the preview borrow still runs after."""
    if preferred is None or winner.source == preferred:
        return
    same_track = set(fold_keys) | {track_key(winner.artist, winner.title)}
    for match in rows:
        row = match.candidate
        if (
            row.source == preferred
            and _has_value(row.external_url)
            and _has_value(row.source_id)
            and track_key(_candidate_artist(row), row.title) in same_track
        ):
            winner.external_url = row.external_url
            winner.source = row.source
            winner.source_id = row.source_id
            return


def _has_usable_url(candidate: CandidateTrack) -> bool:
    return bool(bounded_url(candidate.external_url) or bounded_url(candidate.preview_url))


def _fold_title_abbreviations(title: str) -> str:
    return _TITLE_FOLD_RE.sub(lambda m: _TITLE_FOLD[m.group(0).lower()], title)


def _title_for_compare(title: str) -> str:
    return _fold_title_abbreviations(canonical_title(title))


def _normalized_title(title: str) -> str:
    return normalize_dedup_key(_title_for_compare(title))


def _match_kind(
    proposed_artist: str,
    proposed_title: str,
    proposal: ProposedTrack,
    candidate: CandidateTrack,
) -> tuple[bool, int, bool]:
    if not proposed_artist or not proposed_title:
        return False, _TIER_NONE, False

    candidate_artist_raw = _candidate_artist(candidate)
    candidate_artist = normalize_dedup_key(candidate_artist_raw)
    candidate_title = _normalized_title(candidate.title)

    # Artist identity is one judgement for every title tier: the exact dedup key
    # or the script-gated romanized alias. HOW it held rides along for the contest.
    artist_exact = candidate_artist == proposed_artist
    if not artist_exact and not _same_name(proposal.artist, candidate_artist_raw):
        return False, _TIER_NONE, False

    if candidate_title == proposed_title:
        return True, _TIER_EXACT, artist_exact
    if (
        len(proposed_title.split()) >= 2
        or len(proposed_title) >= 6
    ) and candidate_title.startswith(proposed_title + " "):
        return True, _TIER_PREFIX, artist_exact
    if _same_name(
        _title_for_compare(proposal.title), _title_for_compare(candidate.title)
    ):
        return True, _TIER_LOOSE, artist_exact

    return False, _TIER_NONE, artist_exact


def _alias_contested(rows: list[_Match]) -> bool:
    """Whether a tier's rows reach the proposal's artist only through the romanized
    alias while naming more than one distinct native artist."""
    if not rows or any(match.artist_exact for match in rows):
        return False
    buckets = {
        normalize_dedup_key(_candidate_artist(match.candidate)) for match in rows
    }
    return len(buckets) > 1


def _uncontested_matches(
    matches: list[_Match],
) -> list[_Match]:
    """Reject a romanized proposal that names multiple native TRACKS or ARTISTS.
    A contested exact or prefix tier drops the proposal, artist-exact rows included."""
    exact = [match for match in matches if match.tier == _TIER_EXACT]
    if _alias_contested(exact):
        return []
    if exact:
        return exact
    # Contested before the loose branch, which answers a contested loose tier
    # with the prefix rows below it.
    prefix = [match for match in matches if match.tier == _TIER_PREFIX]
    if _alias_contested(prefix):
        return []
    loose = [match for match in matches if match.tier == _TIER_LOOSE]
    loose_titles = {_normalized_title(match.candidate.title) for match in loose}
    if _alias_contested(loose) or len(loose_titles) > 1:
        return [match for match in matches if match.tier != _TIER_LOOSE]
    return matches


def _same_name(proposed: str, candidate: str) -> bool:
    """One name across two spellings: the same exact key, or the same romanized
    alias when the pair is proven opposite-script. Gated per pair, not proposal."""
    if normalize_dedup_key(proposed) == normalize_dedup_key(candidate):
        return True
    return _opposite_scripts(proposed, candidate) and _loose_equal(
        proposed, candidate
    )


def _ambiguity_order_key(match: _Match) -> tuple[int, int, int, int, int, str]:
    """Winner among one proposal's strict matches: tier, then artist exactness,
    then provider preference, then metadata completeness, then stable id."""
    return (
        match.tier,
        0 if match.artist_exact else 1,
        match.provider_index,
        0 if _has_value(match.candidate.preview_url) else 1,
        -_metadata_completeness(match.candidate),
        match.candidate.id,
    )


def _dedup_order_key(match: _Match) -> tuple[int, int, int, int, int, str]:
    """In-batch dedup keep rule: provider preference FIRST, then the ambiguity
    order, inverting the two leading criteria of _ambiguity_order_key."""
    return (
        match.provider_index,
        match.tier,
        0 if match.artist_exact else 1,
        0 if _has_value(match.candidate.preview_url) else 1,
        -_metadata_completeness(match.candidate),
        match.candidate.id,
    )


async def _timed_search(
    provider: str,
    adapter: SearchAdapter,
    query: str,
    per_name_limit: int,
    record: RequestRecord | None,
) -> list[CandidateTrack]:
    """One provider's search, billed to that provider: the stage timing alone
    cannot say which of the four the fan-out waited on."""
    with substage(record, "verification", provider):
        return await adapter(query, per_name_limit)


async def _search_proposal(
    proposal: ProposedTrack,
    adapters: Sequence[tuple[str, SearchAdapter]],
    per_name_limit: int,
    concurrency: asyncio.Semaphore,
    record: RequestRecord | None,
) -> _SearchResult:
    query = f"{proposal.artist} {proposal.title}"
    async with concurrency:
        results = await asyncio.gather(
            *(
                _timed_search(name, adapter, query, per_name_limit, record)
                for name, adapter in adapters
            ),
            return_exceptions=True,
        )

    proposed_artist = normalize_dedup_key(proposal.artist)
    proposed_title = _normalized_title(proposal.title)
    matches: list[_Match] = []
    top_rows: list[tuple[str, str, str]] = []
    found_results = False
    healthy_responses = 0
    failed_responses = 0
    parse_failed_responses = 0
    for provider_index, ((provider_name, _), provider_results) in enumerate(
        zip(adapters, results)
    ):
        if isinstance(provider_results, ProviderFieldError):
            parse_failed_responses += 1
            logger.warning(
                "catalog provider %s returned malformed data for %r: %s",
                provider_name,
                query,
                provider_results,
            )
            continue
        if isinstance(provider_results, BaseException):
            # Cancellation and shutdown are not provider outcomes to count.
            if not isinstance(provider_results, Exception):
                raise provider_results
            failed_responses += 1
            logger.warning(
                "catalog provider %s failed for %r: %s: %s",
                provider_name,
                query,
                type(provider_results).__name__,
                provider_results,
            )
            continue

        healthy_responses += 1
        found_results = found_results or bool(provider_results)
        top_rows.extend(
            (candidate.source, candidate.artist, candidate.title)
            for candidate in provider_results[:_DEBUG_ROWS_PER_PROVIDER]
        )
        for candidate in provider_results:
            _normalize_transport_fields(candidate)
            accepted, tier, artist_exact = _match_kind(
                proposed_artist,
                proposed_title,
                proposal,
                candidate,
            )
            if accepted:
                matches.append(
                    _Match(
                        candidate=candidate,
                        tier=tier,
                        provider_index=provider_index,
                        artist_exact=artist_exact,
                    )
                )
    return _SearchResult(
        matches=_uncontested_matches(matches),
        found_results=found_results,
        healthy_responses=healthy_responses,
        failed_responses=failed_responses,
        parse_failed_responses=parse_failed_responses,
        top_rows=tuple(top_rows),
    )


async def verify_proposals(
    proposals: Sequence[ProposedTrack],
    provider_order: Sequence[str],
    per_name_limit: int = 5,
    record: RequestRecord | None = None,
    storefront_country: str | None = None,
    preferred: str | None = None,
) -> VerificationBatch:
    # Built before the fan-out: the storefront-bound iTunes adapter reports a
    # dead hint into it while the searches run.
    counts = VerificationCounts()
    adapters = _ordered_adapters(
        provider_order, storefront_country, counts.count_itunes_storefront_failure
    )
    concurrency = asyncio.Semaphore(_VERIFY_CONCURRENCY)
    # No return_exceptions: _search_proposal already classifies every provider
    # failure, so anything escaping it is a matching bug and must surface.
    results = await asyncio.gather(
        *(
            _search_proposal(proposal, adapters, per_name_limit, concurrency, record)
            for proposal in proposals
        )
    )

    # Resolution and folding are separate passes: the fold key is the VERIFIED
    # row's spelling, and the whole population must be known before folding.
    resolved: list[tuple[tuple[str, str], _Match, list[_Match]]] = []
    resolved_tiers: dict[str, int] = {}

    for proposal, result in zip(proposals, results):
        if result.parse_failed_responses:
            counts.provider_parse_error += 1

        if result.matches:
            # Proposal-level evidence, so the winner-level drops come after it.
            counts.strict_resolved += 1
            best = min(result.matches, key=_ambiguity_order_key)
            tier_name = _TIER_NAMES[best.tier]
            resolved_tiers[tier_name] = resolved_tiers.get(tier_name, 0) + 1
            # Last place a proposal's own donors are reachable: the drops below
            # discard the siblings. The fold-level borrow covers cross-proposal ones.
            _borrow_preview(
                best.candidate,
                result.matches,
                {track_key(_candidate_artist(best.candidate), best.candidate.title)},
            )
            if not _has_usable_url(best.candidate):
                counts.dropped_no_preview += 1
                continue
            if bounded_source_id(best.candidate.source_id) is None:
                counts.dropped_invalid_source_id += 1
                continue

            effective_artist = _candidate_artist(best.candidate)
            best.candidate.artist = effective_artist
            resolved.append(
                (track_key(effective_artist, best.candidate.title), best, result.matches)
            )
            continue

        # Log what the providers returned so a miss is diagnosable without a
        # live repro; resolved-but-dropped proposals have their own counters.
        logger.debug(
            "[catalog-verifier] unresolved proposal artist=%r title=%r "
            "outcome=%s rows=%s",
            proposal.artist,
            proposal.title,
            result.outcome,
            list(result.top_rows),
        )
        if result.outcome == "total_failure":
            counts.total_failure += 1
            if result.failed_responses:
                counts.search_error += 1
        elif result.outcome == "mixed_failure":
            counts.mixed_failure += 1
        elif result.outcome == "healthy_empty":
            counts.hallucinated += 1
        elif result.outcome == "ambiguous":
            counts.ambiguous += 1

    # Two proposals for one track (named natively and romanized) can resolve to
    # differently-spelled rows; the index folds them onto one key.
    accepted_keys = TrackAliasIndex(key for key, _, _ in resolved)
    accepted: dict[tuple[str, str], _Match] = {}
    accepted_order: list[tuple[str, str]] = []
    # Every matched row folded under a key, winner included, for the borrow below.
    folded_rows: dict[tuple[str, str], list[_Match]] = {}
    # Every PRE-FOLD key in a bucket; _borrow_preview needs the peer key to reach
    # the other-script sibling carrying the clip.
    folded_keys: dict[tuple[str, str], set[tuple[str, str]]] = {}

    for resolved_key, best, matches in resolved:
        peer = accepted_keys.peer(resolved_key)
        key = peer if peer in accepted else resolved_key
        current = accepted.get(key)
        if current is None:
            accepted[key] = best
            accepted_order.append(key)
        elif _dedup_order_key(best) < _dedup_order_key(current):
            accepted[key] = best
        folded_rows.setdefault(key, []).extend(matches)
        folded_keys.setdefault(key, {key}).add(resolved_key)

    for key in accepted_order:
        winner = accepted[key].candidate
        _relink_preferred(winner, folded_rows[key], folded_keys[key], preferred)
        _borrow_preview(winner, folded_rows[key], folded_keys[key])

    batch = VerificationBatch(
        candidates=[accepted[key].candidate for key in accepted_order],
        counts=counts,
        resolved_tiers=resolved_tiers,
    )
    logger.info(
        "[catalog-verifier] counts=%s resolved_tiers=%s",
        vars(batch.counts),
        batch.resolved_tiers,
    )
    return batch
