from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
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
    dropped_no_preview: int = 0
    dropped_invalid_source_id: int = 0
    search_error: int = 0


@dataclass
class VerificationBatch:
    candidates: list[CandidateTrack]
    counts: VerificationCounts


_SEARCH_ADAPTERS: dict[str, SearchAdapter] = {
    "deezer": search_deezer,
    "itunes": search_itunes,
    "youtube": search_youtube,
    "spotify": search_spotify,
}

# Proposals searched at once. Each one fans out to every adapter, so the real
# outbound width is this times the provider count: a full batch (30 proposals,
# 4 adapters) would otherwise open 120 concurrent requests and trip provider
# quotas, whose errors are swallowed per-provider in _search_proposal and read
# downstream as hallucinated/ambiguous. Matches the enrichment fan-out width.
_VERIFY_CONCURRENCY = 10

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

# Match tiers, best to worst. Exact always wins; loose (cross-script) only
# applies when no exact match exists and never outranks it; prefix is the
# weakest accepted tier (a longer candidate title starting with the proposal).
_TIER_EXACT = 0
_TIER_LOOSE = 1
_TIER_PREFIX = 2
_TIER_NONE = 3  # rejected candidate; tier value unused since accepted=False

# Closed set of title abbreviation <-> spelled-out equivalences (spec: fixed
# lookup, not fuzzy matching). Applied before the equality check so "Ver."
# and "Version" (etc.) compare equal without touching qualifier stripping
# (_QUALIFIER_BODY in text_normalize.py) or track identity.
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


def _ordered_adapters(provider_order: Sequence[str]) -> list[tuple[str, SearchAdapter]]:
    adapters: list[tuple[str, SearchAdapter]] = []
    for raw_name in provider_order:
        name = raw_name.strip().lower()
        adapter = _SEARCH_ADAPTERS.get(name)
        if adapter is not None:
            adapters.append((name, adapter))
    return adapters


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


def _has_usable_url(candidate: CandidateTrack) -> bool:
    return _has_value(candidate.external_url) or _has_value(candidate.preview_url)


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
) -> tuple[bool, int]:
    if not proposed_artist or not proposed_title:
        return False, _TIER_NONE

    candidate_artist_raw = _candidate_artist(candidate)
    candidate_artist = normalize_dedup_key(candidate_artist_raw)
    candidate_title = _normalized_title(candidate.title)

    if candidate_artist == proposed_artist:
        if candidate_title == proposed_title:
            return True, _TIER_EXACT
        if (
            len(proposed_title.split()) >= 2
            or len(proposed_title) >= 6
        ) and candidate_title.startswith(proposed_title + " "):
            return True, _TIER_PREFIX

    if _same_name(proposal.artist, candidate_artist_raw) and _same_name(
        _title_for_compare(proposal.title), _title_for_compare(candidate.title)
    ):
        return True, _TIER_LOOSE

    return False, _TIER_NONE


def _same_name(proposed: str, candidate: str) -> bool:
    """One name across the two spellings: the same exact key, or the same
    romanized alias when the pair is proven opposite-script.

    Gated per pair rather than per proposal: a proposal that carries non-Latin
    script in its artist must not license romanized matching of its Latin
    title against an unrelated one (and two natives never license each other).
    """
    if normalize_dedup_key(proposed) == normalize_dedup_key(candidate):
        return True
    return _opposite_scripts(proposed, candidate) and _loose_equal(
        proposed, candidate
    )


def _match_key(match: _Match) -> tuple[int, int, int, int, str]:
    return (
        match.tier,
        match.provider_index,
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
    """One provider's search, billed to that provider. The stage timing alone
    cannot say which of the four the fan-out was waiting on, which is what a
    per-provider budget needs."""
    with substage(record, "verification", provider):
        return await adapter(query, per_name_limit)


async def _search_proposal(
    proposal: ProposedTrack,
    adapters: Sequence[tuple[str, SearchAdapter]],
    per_name_limit: int,
    concurrency: asyncio.Semaphore,
    record: RequestRecord | None,
) -> tuple[list[_Match], bool, bool]:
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
    found_results = False
    responded = False
    for provider_index, ((provider_name, _), provider_results) in enumerate(
        zip(adapters, results)
    ):
        if isinstance(provider_results, BaseException):
            logger.warning(
                "catalog provider %s failed for %r: %s",
                provider_name,
                query,
                provider_results,
            )
            continue

        responded = True
        found_results = found_results or bool(provider_results)
        for candidate in provider_results:
            accepted, tier = _match_kind(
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
                    )
                )
    return matches, found_results, responded


async def verify_proposals(
    proposals: Sequence[ProposedTrack],
    provider_order: Sequence[str],
    per_name_limit: int = 5,
    record: RequestRecord | None = None,
) -> VerificationBatch:
    adapters = _ordered_adapters(provider_order)
    concurrency = asyncio.Semaphore(_VERIFY_CONCURRENCY)
    # No return_exceptions here: every provider failure is already caught by the
    # inner gather and reported as search_error, so anything escaping a
    # _search_proposal is a bug in matching and must surface, not be counted.
    results = await asyncio.gather(
        *(
            _search_proposal(proposal, adapters, per_name_limit, concurrency, record)
            for proposal in proposals
        )
    )

    counts = VerificationCounts()
    # Resolution and folding are separate passes. The key a proposal is folded
    # on is the VERIFIED row's spelling, not the proposal's — providers answer
    # in whatever script they hold — so it exists only after the drops below,
    # and the whole population has to be known before the first fold: the alias
    # index widens identity only when a romanization names exactly one other
    # key. Folding as we resolved would hide the crowd from it, and a romanized
    # row arriving first would bridge two native titles that merely read alike.
    resolved: list[tuple[tuple[str, str], _Match]] = []

    for matches, found_results, responded in results:
        if matches:
            counts.strict_resolved += 1
            best = min(matches, key=_match_key)
            if not _has_usable_url(best.candidate):
                counts.dropped_no_preview += 1
                continue
            if not _has_value(best.candidate.source_id):
                counts.dropped_invalid_source_id += 1
                continue

            effective_artist = _candidate_artist(best.candidate)
            best.candidate.artist = effective_artist
            resolved.append(
                (track_key(effective_artist, best.candidate.title), best)
            )
            continue

        if not responded:
            counts.search_error += 1
        elif not found_results:
            counts.hallucinated += 1
        else:
            counts.ambiguous += 1

    # Two proposals for one track (the LLM naming it natively and romanized)
    # can resolve through different providers to differently-spelled rows; the
    # index folds the second onto the first's key so the batch delivers one.
    accepted_keys = TrackAliasIndex(key for key, _ in resolved)
    accepted: dict[tuple[str, str], _Match] = {}
    accepted_order: list[tuple[str, str]] = []

    for key, best in resolved:
        peer = accepted_keys.peer(key)
        key = peer if peer in accepted else key
        current = accepted.get(key)
        if current is None:
            accepted[key] = best
            accepted_order.append(key)
        elif _match_key(best) < _match_key(current):
            accepted[key] = best

    batch = VerificationBatch(
        candidates=[accepted[key].candidate for key in accepted_order],
        counts=counts,
    )
    logger.info("[catalog-verifier] counts=%s", vars(batch.counts))
    return batch
