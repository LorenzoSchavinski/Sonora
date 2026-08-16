from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.catalog.search.candidate import CandidateTrack
from app.catalog.search.deezer_search import search_deezer
from app.catalog.search.itunes_search import search_itunes
from app.catalog.search.spotify_search import search_spotify
from app.catalog.search.youtube_search import search_youtube
from app.catalog.text_normalize import canonical_title, normalize_dedup_key, track_key
from app.services.proposer import ProposedTrack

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

_COLLABORATION_SUFFIX_RE = re.compile(
    r"\s+(?:feat\.?|ft\.?|with)\s+.*$", re.IGNORECASE
)


@dataclass(frozen=True)
class _Match:
    candidate: CandidateTrack
    exact: bool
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
    return _COLLABORATION_SUFFIX_RE.sub("", selected_artist).strip()


def _metadata_completeness(candidate: CandidateTrack) -> int:
    return sum(
        _has_value(getattr(candidate, field_name))
        for field_name in _METADATA_FIELDS
    )


def _has_usable_url(candidate: CandidateTrack) -> bool:
    return _has_value(candidate.external_url) or _has_value(candidate.preview_url)


def _normalized_title(title: str) -> str:
    return normalize_dedup_key(canonical_title(title))


def _match_kind(
    proposed_artist: str,
    proposed_title: str,
    candidate: CandidateTrack,
) -> tuple[bool, bool]:
    if not proposed_artist or not proposed_title:
        return False, False
    if normalize_dedup_key(_candidate_artist(candidate)) != proposed_artist:
        return False, False

    candidate_title = _normalized_title(candidate.title)
    if candidate_title == proposed_title:
        return True, True
    if not (
        len(proposed_title.split()) >= 2
        or len(proposed_title) >= 6
    ):
        return False, False
    return candidate_title.startswith(proposed_title + " "), False


def _match_key(match: _Match) -> tuple[int, int, int, int, str]:
    return (
        0 if match.exact else 1,
        match.provider_index,
        0 if _has_value(match.candidate.preview_url) else 1,
        -_metadata_completeness(match.candidate),
        match.candidate.id,
    )


async def _search_proposal(
    proposal: ProposedTrack,
    adapters: Sequence[tuple[str, SearchAdapter]],
    per_name_limit: int,
) -> tuple[list[_Match], bool, bool]:
    query = f"{proposal.artist} {proposal.title}"
    results = await asyncio.gather(
        *(adapter(query, per_name_limit) for _, adapter in adapters),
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
            accepted, exact = _match_kind(
                proposed_artist,
                proposed_title,
                candidate,
            )
            if accepted:
                matches.append(
                    _Match(
                        candidate=candidate,
                        exact=exact,
                        provider_index=provider_index,
                    )
                )
    return matches, found_results, responded


async def verify_proposals(
    proposals: Sequence[ProposedTrack],
    provider_order: Sequence[str],
    per_name_limit: int = 5,
) -> VerificationBatch:
    adapters = _ordered_adapters(provider_order)
    results = await asyncio.gather(
        *(
            _search_proposal(proposal, adapters, per_name_limit)
            for proposal in proposals
        )
    )

    counts = VerificationCounts()
    accepted: dict[tuple[str, str], _Match] = {}
    accepted_order: list[tuple[str, str]] = []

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
            key = track_key(effective_artist, best.candidate.title)
            current = accepted.get(key)
            if current is None:
                accepted[key] = best
                accepted_order.append(key)
            elif _match_key(best) < _match_key(current):
                accepted[key] = best
            continue

        if not responded:
            counts.search_error += 1
        elif not found_results:
            counts.hallucinated += 1
        else:
            counts.ambiguous += 1

    batch = VerificationBatch(
        candidates=[accepted[key].candidate for key in accepted_order],
        counts=counts,
    )
    logger.info("[catalog-verifier] counts=%s", vars(batch.counts))
    return batch
