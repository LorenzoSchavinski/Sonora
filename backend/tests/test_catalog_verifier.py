from collections.abc import Awaitable, Callable

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import loose_equal, opposite_scripts
from app.services import catalog_verifier
from app.services.catalog_verifier import verify_proposals
from app.services.proposer import ProposedTrack


class _CollidingTrackIndex(TrackAliasIndex):
    """Every verified key romanizes onto one alias — worst case for the fold.

    Forced through the `_alias` seam for the reason given in
    tests/test_alias_index.py: which strings actually collide is pykakasi /
    pypinyin dictionary data, not behaviour of ours.
    """

    _alias = staticmethod(lambda key: ("natsume", "shi"))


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


async def test_unplayable_match_counts_both_the_match_and_its_drop(monkeypatch):
    """Drop-cause accounting the shortage causes read: `strict_resolved` counts
    the match, `dropped_no_preview` counts it leaving, and nothing is
    delivered. Downstream this is what separates "we found nothing usable" from
    "you already heard it" — so both counters must be present at once."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "1", "Idioteque", preview_url=None)]),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(
        strict_resolved=1, dropped_no_preview=1
    )
    assert batch.candidates == []


async def test_match_without_source_id_counts_its_own_drop_reason(monkeypatch):
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "", "Idioteque")]),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(
        strict_resolved=1, dropped_invalid_source_id=1
    )
    assert batch.candidates == []


async def test_a_collaboration_credit_proposal_never_matches_its_lead_artist(
    monkeypatch,
):
    """Why every proposal source has to reduce credits to the lead artist
    (text_normalize.primary_credit): the verifier normalizes the CANDIDATE's
    credit and then compares the proposal verbatim, so a proposal spelled
    "X feat. Y" cannot match the catalog row for a track that really exists."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate("deezer", "1", "Telltale Signs", artist="Sobs")]),
    )

    unparsed = await verify_proposals(
        [ProposedTrack(artist="Sobs feat. Cavetown", title="Telltale Signs")],
        ["deezer"],
    )
    parsed = await verify_proposals(
        [ProposedTrack(artist="Sobs", title="Telltale Signs")],
        ["deezer"],
    )

    assert unparsed.candidates == []
    assert [candidate.artist for candidate in parsed.candidates] == ["Sobs"]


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


async def test_cross_script_loose_match_resolves_native_script_vs_romanized(monkeypatch):
    # Real bug case: MB gives native-script artist/title, iTunes indexes the
    # romanized form. Both artist and title mismatch under strict comparison.
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for(
            [
                _candidate(
                    "itunes",
                    "1",
                    "Misery (Hyperphantasia Version)",
                    artist="Tokyo Tefutefu",
                )
            ]
        ),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="TOKYOてふてふ", title="misery (Hyperphantasia Ver.)")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    assert batch.candidates[0].title == "Misery (Hyperphantasia Version)"


async def test_two_spellings_of_one_track_collapse_into_one_candidate(monkeypatch):
    # The proposer named the same track twice, once natively and once
    # romanized; each proposal resolves to the provider row spelled its way.
    # Both are the same track, so the batch must deliver it once.
    rows = {
        "TOKYOてふてふ Misery": _candidate("itunes", "1", "Misery", artist="TOKYOてふてふ"),
        "Tokyo Tefutefu Misery": _candidate("itunes", "2", "Misery", artist="Tokyo Tefutefu"),
    }

    async def by_query(query: str, limit: int) -> list[CandidateTrack]:
        row = rows.get(query)
        return [row] if row else []

    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "itunes", by_query)
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [
            ProposedTrack(artist="TOKYOてふてふ", title="Misery"),
            ProposedTrack(artist="Tokyo Tefutefu", title="Misery"),
        ],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=2)
    assert [candidate.source_id for candidate in batch.candidates] == ["1"]


def _rows_by_query(rows: dict[str, CandidateTrack]):
    """Adapter that answers each proposal with its own row and nothing else."""

    async def by_query(query: str, limit: int) -> list[CandidateTrack]:
        row = rows.get(query)
        return [row] if row else []

    return by_query


async def test_a_verified_romanized_row_does_not_bridge_two_natives(monkeypatch):
    """Three proposals whose verified rows all romanize alike are three tracks.
    Each native/romanized pair looks legitimate on its own, so folding them one
    pair at a time — with the romanized row resolved first — would deliver two
    unrelated natives as one candidate."""
    monkeypatch.setattr(catalog_verifier, "TrackAliasIndex", _CollidingTrackIndex)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _rows_by_query(
            {
                "Natsume Shi": _candidate("itunes", "1", "Shi", artist="Natsume"),
                "夏目 时": _candidate("itunes", "2", "时", artist="夏目"),
                "夏目 十": _candidate("itunes", "3", "十", artist="夏目"),
            }
        ),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [
            ProposedTrack(artist="Natsume", title="Shi"),
            ProposedTrack(artist="夏目", title="时"),
            ProposedTrack(artist="夏目", title="十"),
        ],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=3)
    assert [candidate.source_id for candidate in batch.candidates] == ["1", "2", "3"]


async def test_a_verified_romanized_row_still_folds_onto_the_one_native(monkeypatch):
    """Same colliding romanization and same ordering, nothing else contesting
    it: still one candidate, so resolving the romanized row first is not what
    keeps the case above split."""
    monkeypatch.setattr(catalog_verifier, "TrackAliasIndex", _CollidingTrackIndex)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _rows_by_query(
            {
                "Natsume Shi": _candidate("itunes", "1", "Shi", artist="Natsume"),
                "夏目 时": _candidate("itunes", "2", "时", artist="夏目"),
            }
        ),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [
            ProposedTrack(artist="Natsume", title="Shi"),
            ProposedTrack(artist="夏目", title="时"),
        ],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=2)
    assert [candidate.source_id for candidate in batch.candidates] == ["1"]


async def test_latin_only_comparison_never_invokes_loose_equal(monkeypatch):
    calls: list[tuple[str, str]] = []
    original = catalog_verifier._loose_equal

    def spy(a: str, b: str) -> bool:
        calls.append((a, b))
        return original(a, b)

    monkeypatch.setattr(catalog_verifier, "_loose_equal", spy)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "1", "Idioteque")]),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes", "deezer"],
    )

    assert calls == []


async def test_exact_native_script_match_wins_without_loose_fallback(monkeypatch):
    calls: list[tuple[str, str]] = []
    original = catalog_verifier._loose_equal

    def spy(a: str, b: str) -> bool:
        calls.append((a, b))
        return original(a, b)

    monkeypatch.setattr(catalog_verifier, "_loose_equal", spy)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "1", "桜の歌", artist="夏目")]),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="夏目", title="桜の歌")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    assert calls == []


async def test_distinct_cjk_titles_do_not_falsely_loose_match(monkeypatch):
    # Different kanji, different meanings — must not collapse even though
    # both sides are CJK and trip the script gate.
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "1", "雪の歌", artist="夏目")]),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="夏目", title="桜の歌")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(ambiguous=1)
    assert batch.candidates == []


async def test_two_native_titles_are_never_paired_by_the_loose_tier(monkeypatch):
    """The romanizer can equate two unrelated native strings (时 and 十 both
    read "shi"). What keeps them apart is the opposite-script gate, not loose
    equality — forced True here so the assertion pins the gate rather than the
    dictionary data of pykakasi/pypinyin."""
    monkeypatch.setattr(catalog_verifier, "_loose_equal", lambda a, b: True)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "1", "十", artist="夏目")]),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="夏目", title="时")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(ambiguous=1)
    assert batch.candidates == []


def test_title_fold_ver_version_both_directions():
    abbreviated = catalog_verifier._normalized_title("Song (Story Ver.)")
    spelled_out = catalog_verifier._normalized_title("Song (Story Version)")
    assert abbreviated == spelled_out


def test_title_fold_vol_volume_both_directions():
    abbreviated = catalog_verifier._normalized_title("Best Hits Vol. 2")
    spelled_out = catalog_verifier._normalized_title("Best Hits Volume 2")
    assert abbreviated == spelled_out


def test_title_fold_pt_part_both_directions():
    abbreviated = catalog_verifier._normalized_title("Story Pt. 1")
    spelled_out = catalog_verifier._normalized_title("Story Part 1")
    assert abbreviated == spelled_out


def test_title_fold_does_not_overmatch_unlisted_qualifier():
    # "Ver." folds to "Version" token-for-token, but the rest of the
    # qualifier ("Extended" vs "Edition") is untouched — no over-matching.
    folded = catalog_verifier._normalized_title("Song (Extended Ver.)")
    unrelated = catalog_verifier._normalized_title("Song (Extended Edition)")
    assert folded != unrelated


def test_verifier_reuses_the_shared_text_normalize_helpers_unchanged():
    # Relocation proof: catalog_verifier's script-gate/loose-match helpers are
    # the exact same functions exported by text_normalize.py, not local
    # reimplementations, and their behavior is unchanged post-move.
    assert catalog_verifier._loose_equal is loose_equal
    assert catalog_verifier._opposite_scripts is opposite_scripts
    assert catalog_verifier._loose_equal("Tokyo Tefutefu", "TOKYOてふてふ")
    assert catalog_verifier._opposite_scripts("Tokyo Tefutefu", "TOKYOてふてふ")
    assert not catalog_verifier._opposite_scripts("Tokyo Tefutefu", "Radiohead")
    assert not catalog_verifier._opposite_scripts("夏目", "TOKYOてふてふ")


async def test_title_fold_resolves_via_exact_tier_not_loose(monkeypatch):
    calls: list[tuple[str, str]] = []
    original = catalog_verifier._loose_equal

    def spy(a: str, b: str) -> bool:
        calls.append((a, b))
        return original(a, b)

    monkeypatch.setattr(catalog_verifier, "_loose_equal", spy)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for(
            [_candidate("itunes", "1", "Idioteque (Reprise Version)")]
        ),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque (Reprise Ver.)")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    assert calls == []
