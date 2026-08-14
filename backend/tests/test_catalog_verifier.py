from collections.abc import Awaitable, Callable

from app.catalog.search.candidate import CandidateTrack
from app.services import catalog_verifier
from app.services.catalog_verifier import verify_proposals
from app.services.proposer import ProposedTrack


async def _raising_adapter(query: str, limit: int) -> list[CandidateTrack]:
    raise RuntimeError("provider unreachable")


async def _empty_adapter(query: str, limit: int) -> list[CandidateTrack]:
    return []


def _adapter_for(
    candidates: list[CandidateTrack],
) -> Callable[[str, int], Awaitable[list[CandidateTrack]]]:
    async def adapter(query: str, limit: int) -> list[CandidateTrack]:
        return list(candidates)

    return adapter


def _candidate(
    source: str,
    source_id: str,
    title: str,
    *,
    artist: str = "Radiohead",
    primary_artist: str | None = None,
    preview_url: str | None = "https://example.test/preview.mp3",
) -> CandidateTrack:
    return CandidateTrack(
        source=source,
        source_id=source_id,
        title=title,
        artist=artist,
        primary_artist=primary_artist,
        preview_url=preview_url,
    )


async def test_all_adapters_raising_counts_search_error_not_hallucinated(monkeypatch):
    provider_order = list(catalog_verifier._SEARCH_ADAPTERS)
    for provider in provider_order:
        monkeypatch.setitem(
            catalog_verifier._SEARCH_ADAPTERS,
            provider,
            _raising_adapter,
        )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        provider_order,
    )

    assert batch.counts == catalog_verifier.VerificationCounts(search_error=1)
    assert batch.candidates == []


async def test_healthy_empty_adapters_count_hallucination(monkeypatch):
    provider_order = list(catalog_verifier._SEARCH_ADAPTERS)
    for provider in provider_order:
        monkeypatch.setitem(
            catalog_verifier._SEARCH_ADAPTERS,
            provider,
            _empty_adapter,
        )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        provider_order,
    )

    assert batch.counts == catalog_verifier.VerificationCounts(hallucinated=1)
    assert batch.candidates == []


async def test_mixed_provider_failure_keeps_strict_success(monkeypatch):
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _raising_adapter,
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate("deezer", "123", "Idioteque")]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    assert [candidate.source for candidate in batch.candidates] == ["deezer"]
