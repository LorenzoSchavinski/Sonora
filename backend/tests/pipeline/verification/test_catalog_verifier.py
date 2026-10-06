from collections.abc import Awaitable, Callable

import pytest

from app.catalog.search.candidate import CandidateTrack, ProviderFieldError
from app.services import catalog_verifier
from app.services.catalog_verifier import verify_proposals
from app.services.proposer import ProposedTrack


async def _raising_adapter(query: str, limit: int) -> list[CandidateTrack]:
    raise RuntimeError("provider unreachable")


async def _empty_adapter(query: str, limit: int) -> list[CandidateTrack]:
    return []


async def _provider_parse_error_adapter(
    query: str, limit: int
) -> list[CandidateTrack]:
    raise ProviderFieldError("response", "expected an object")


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
    external_url: str | None = None,
) -> CandidateTrack:
    return CandidateTrack(
        source=source,
        source_id=source_id,
        title=title,
        artist=artist,
        primary_artist=primary_artist,
        preview_url=preview_url,
        external_url=external_url,
    )


@pytest.mark.parametrize(
    "providers_with_parse_error,expected_counts",
    [
        pytest.param(
            ("itunes",),
            catalog_verifier.VerificationCounts(provider_parse_error=1, total_failure=1),
            id="single_provider_parse_error_is_total_failure",
        ),
        pytest.param(
            ("itunes", "deezer"),
            catalog_verifier.VerificationCounts(provider_parse_error=1, total_failure=1),
            id="all_providers_parse_error_is_total_failure_not_healthy_empty",
        ),
    ],
)
async def test_provider_field_error_counts_parse_error_without_strict_resolution(
    monkeypatch, providers_with_parse_error, expected_counts
):
    for provider in providers_with_parse_error:
        monkeypatch.setitem(
            catalog_verifier._SEARCH_ADAPTERS, provider, _provider_parse_error_adapter
        )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        list(providers_with_parse_error),
    )

    assert batch.counts == expected_counts
    assert batch.counts.strict_resolved == 0
    assert batch.candidates == []


async def test_provider_parse_error_mixed_with_empty_is_mixed_failure(monkeypatch):
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _provider_parse_error_adapter,
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(
        mixed_failure=1,
        provider_parse_error=1,
    )
    assert batch.candidates == []


async def test_provider_parse_error_mixed_with_match_keeps_strict_success(monkeypatch):
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _provider_parse_error_adapter,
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

    assert batch.counts == catalog_verifier.VerificationCounts(
        strict_resolved=1,
        provider_parse_error=1,
    )
    assert [candidate.source for candidate in batch.candidates] == ["deezer"]


@pytest.mark.parametrize(
    "source_id,preview_url,expected_counts",
    [
        pytest.param(
            "1", None,
            catalog_verifier.VerificationCounts(strict_resolved=1, dropped_no_preview=1),
            # A match dropped for playability counts in both counters at
            # once, which is what separates "nothing usable" from "you
            # already heard it".
            id="unplayable_match_counts_both_the_match_and_its_drop",
        ),
        pytest.param(
            "", "https://example.test/preview.mp3",
            catalog_verifier.VerificationCounts(
                strict_resolved=1, dropped_invalid_source_id=1
            ),
            id="match_without_source_id_counts_its_own_drop_reason",
        ),
    ],
)
async def test_dropped_match_counts_both_the_match_and_its_reason(
    monkeypatch, source_id, preview_url, expected_counts
):
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", source_id, "Idioteque", preview_url=preview_url)]),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes", "deezer"],
    )

    assert batch.counts == expected_counts
    assert batch.candidates == []


async def test_a_collaboration_credit_proposal_never_matches_its_lead_artist(
    monkeypatch,
):
    """The verifier normalizes the candidate's credit but compares the proposal
    verbatim, so "X feat. Y" cannot match a track that really exists."""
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


async def test_provider_outcome_matrix_distinguishes_empty_mixed_and_total_failure(
    monkeypatch,
):
    async def run(left, right):
        monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "itunes", left)
        monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", right)
        return await verify_proposals(
            [ProposedTrack(artist="Radiohead", title="Idioteque")],
            ["itunes", "deezer"],
        )

    healthy_empty = await run(_empty_adapter, _empty_adapter)
    assert healthy_empty.counts == catalog_verifier.VerificationCounts(hallucinated=1)

    mixed_empty = await run(_raising_adapter, _empty_adapter)
    assert mixed_empty.counts == catalog_verifier.VerificationCounts(mixed_failure=1)

    mixed_success = await run(
        _raising_adapter,
        _adapter_for([_candidate("deezer", "123", "Idioteque")]),
    )
    assert mixed_success.counts == catalog_verifier.VerificationCounts(
        strict_resolved=1
    )

    # The healthy provider's rows decide: a provider down does not hide the miss.
    mixed_ambiguous = await run(
        _raising_adapter,
        _adapter_for([_candidate("deezer", "123", "Everything In Its Right Place")]),
    )
    assert mixed_ambiguous.counts == catalog_verifier.VerificationCounts(ambiguous=1)

    total_failure = await run(_raising_adapter, _raising_adapter)
    assert total_failure.counts == catalog_verifier.VerificationCounts(
        search_error=1,
        total_failure=1,
    )


@pytest.mark.parametrize(
    ("source_id", "preview_url", "expected"),
    [
        ("", "https://example.test/preview.mp3", "dropped_invalid_source_id"),
        ("1", "not-a-url", "dropped_no_preview"),
        (" 1 ", " https://example.test/preview.mp3 ", "strict_resolved"),
    ],
)
async def test_source_ids_and_urls_require_bounded_strings(
    monkeypatch, source_id, preview_url, expected
):
    candidate = _candidate("itunes", source_id, "Idioteque", preview_url=preview_url)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([candidate]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes"],
    )

    assert getattr(batch.counts, expected) == 1
    assert batch.counts.strict_resolved == 1
    if expected == "strict_resolved":
        assert candidate.source_id == "1"
        assert candidate.preview_url == "https://example.test/preview.mp3"


async def test_proposal_counter_equation_keeps_drops_out_of_outcome_counts(monkeypatch):
    rows = {
        "Radiohead Playable": [_candidate("itunes", "1", "Playable")],
        "Radiohead No Preview": [
            _candidate("itunes", "2", "No Preview", preview_url=None)
        ],
        "Radiohead No Id": [_candidate("itunes", "", "No Id")],
        "Radiohead Ambiguous": [_candidate("itunes", "3", "Other")],
        "Radiohead Empty": [],
    }

    async def by_query(query: str, limit: int) -> list[CandidateTrack]:
        if query == "Radiohead Error":
            raise RuntimeError("provider unreachable")
        if query == "Radiohead Parse":
            raise ProviderFieldError("response", "expected an object")
        return list(rows[query])

    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "itunes", by_query)
    proposals = [
        ProposedTrack(artist="Radiohead", title=title)
        for title in (
            "Playable",
            "No Preview",
            "No Id",
            "Ambiguous",
            "Empty",
            "Error",
            "Parse",
        )
    ]

    batch = await verify_proposals(proposals, ["itunes"])
    counts = batch.counts

    assert len(proposals) == (
        counts.strict_resolved
        + counts.ambiguous
        + counts.hallucinated
        + counts.search_error
        + counts.provider_parse_error
    )
    assert counts.strict_resolved == (
        len(batch.candidates)
        + counts.dropped_no_preview
        + counts.dropped_invalid_source_id
    )
    assert counts.mixed_failure == 0
    assert counts.provider_parse_error == 1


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
    # The proposer named one track twice, natively and romanized; each proposal
    # resolves to its own provider row, and the batch must deliver it once.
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


async def test_in_batch_dedup_keeps_by_provider_preference_before_match_tier(monkeypatch):
    """Duplicates collapse by provider preference FIRST and ambiguity order
    second, so the itunes row is kept even though its match tier is weaker."""
    async def itunes_adapter(query: str, limit: int) -> list[CandidateTrack]:
        return (
            [_candidate("itunes", "i1", "New Dawn Fades", artist="X")]
            if query == "X New Dawn"
            else []
        )

    async def deezer_adapter(query: str, limit: int) -> list[CandidateTrack]:
        return (
            [_candidate("deezer", "d1", "New Dawn Fades", artist="X")]
            if query == "X New Dawn Fades"
            else []
        )

    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "itunes", itunes_adapter)
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", deezer_adapter)

    batch = await verify_proposals(
        [
            ProposedTrack(artist="X", title="New Dawn Fades"),
            ProposedTrack(artist="X", title="New Dawn"),
        ],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=2)
    assert [candidate.source_id for candidate in batch.candidates] == ["i1"]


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


@pytest.mark.parametrize(
    "abbreviated_input,spelled_out_input",
    [
        ("Song (Story Ver.)", "Song (Story Version)"),
        ("Best Hits Vol. 2", "Best Hits Volume 2"),
    ],
)
def test_title_fold_qualifier_abbreviations_both_directions(
    abbreviated_input, spelled_out_input
):
    assert (
        catalog_verifier._normalized_title(abbreviated_input)
        == catalog_verifier._normalized_title(spelled_out_input)
    )


def test_title_fold_does_not_overmatch_unlisted_qualifier():
    # "Ver." folds to "Version" token-for-token, but the rest of the
    # qualifier ("Extended" vs "Edition") is untouched — no over-matching.
    folded = catalog_verifier._normalized_title("Song (Extended Ver.)")
    unrelated = catalog_verifier._normalized_title("Song (Extended Edition)")
    assert folded != unrelated


async def test_version_qualifiers_fold_onto_one_delivered_candidate(monkeypatch):
    """Two proposals for one track resolve on different providers and fold to
    one delivered candidate, kept by provider preference."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _rows_by_query({"Radiohead Creep": _candidate("deezer", "1", "Creep")}),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _rows_by_query(
            {
                "Radiohead Creep (Remastered 2011)": _candidate(
                    "itunes", "2", "Creep (Remastered 2011)"
                )
            }
        ),
    )

    batch = await verify_proposals(
        [
            ProposedTrack(artist="Radiohead", title="Creep"),
            ProposedTrack(artist="Radiohead", title="Creep (Remastered 2011)"),
        ],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=2)
    assert [candidate.source_id for candidate in batch.candidates] == ["2"]


# --- preview borrowed across rows, external_url never -------------------------

_ITUNES_TRACK = "https://itunes.example/track"
_DEEZER_CLIP = "https://deezer.example/preview.mp3"
_ITUNES_CLIP = "https://itunes.example/preview.m4a"


@pytest.mark.parametrize(
    "winner_has_own_preview",
    [
        pytest.param(False, id="winner_without_preview_borrows_the_losing_clip"),
        pytest.param(True, id="winner_with_its_own_preview_keeps_it"),
    ],
)
async def test_winner_preview_borrow(monkeypatch, winner_has_own_preview):
    winner_preview_url = _ITUNES_CLIP if winner_has_own_preview else None
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for(
            [_candidate(
                "itunes", "1", "Creep",
                preview_url=winner_preview_url, external_url=_ITUNES_TRACK,
            )]
        ),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for(
            [_candidate(
                "deezer", "2", "Creep",
                preview_url=_DEEZER_CLIP, external_url="https://deezer.example/track",
            )]
        ),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Creep")], ["itunes", "deezer"]
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    (delivered,) = batch.candidates
    assert delivered.source_id == "1"
    assert delivered.external_url == _ITUNES_TRACK
    assert delivered.preview_url == (_ITUNES_CLIP if winner_has_own_preview else _DEEZER_CLIP)


async def test_borrow_prefers_deezer_over_itunes_when_both_losers_have_clips(monkeypatch):
    """A clip-less preferred provider (youtube) wins the row; Deezer lends the
    clip ahead of iTunes regardless of iTunes' earlier provider index."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "youtube",
        _adapter_for(
            [
                _candidate(
                    "youtube", "y1", "Creep",
                    preview_url=None, external_url="https://youtube.example/watch",
                )
            ]
        ),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "i1", "Creep", preview_url=_ITUNES_CLIP)]),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate("deezer", "d1", "Creep", preview_url=_DEEZER_CLIP)]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Creep")],
        ["youtube", "itunes", "deezer"],
    )

    (delivered,) = batch.candidates
    assert delivered.source_id == "y1"
    assert delivered.external_url == "https://youtube.example/watch"
    assert delivered.preview_url == _DEEZER_CLIP


async def test_no_row_with_a_clip_leaves_the_preview_empty_and_the_url_gate_intact(
    monkeypatch,
):
    """Nothing to borrow: the preview stays empty and the delivery gate still
    drops the winner."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _rows_by_query(
            {
                "Radiohead Creep": _candidate(
                    "itunes", "1", "Creep", preview_url=None, external_url=_ITUNES_TRACK
                ),
                "Radiohead Bones": _candidate("itunes", "3", "Bones", preview_url=None),
            }
        ),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _rows_by_query(
            {
                "Radiohead Creep": _candidate("deezer", "2", "Creep", preview_url=None),
                "Radiohead Bones": _candidate("deezer", "4", "Bones", preview_url=None),
            }
        ),
    )

    batch = await verify_proposals(
        [
            ProposedTrack(artist="Radiohead", title="Creep"),
            ProposedTrack(artist="Radiohead", title="Bones"),
        ],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(
        strict_resolved=2, dropped_no_preview=1
    )
    (delivered,) = batch.candidates
    assert delivered.source_id == "1"
    assert delivered.preview_url is None
    assert delivered.external_url == _ITUNES_TRACK


async def test_a_linkless_clipless_winner_borrows_instead_of_being_dropped(monkeypatch):
    """The borrow runs BEFORE the drop gate: a winner with neither link nor
    clip would otherwise be discarded together with its donor sibling."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "youtube",
        _adapter_for(
            [
                _candidate(
                    "youtube", "y1", "Creep",
                    preview_url=None, external_url=None,
                )
            ]
        ),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate("deezer", "d1", "Creep", preview_url=_DEEZER_CLIP)]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Creep")],
        ["youtube", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    assert batch.counts.dropped_no_preview == 0
    (delivered,) = batch.candidates
    assert delivered.source_id == "y1"
    assert delivered.preview_url == _DEEZER_CLIP
    assert delivered.external_url is None


# --- preferred catalog relink -------------------------------------------------

_SPOTIFY_TRACK = "https://spotify.example/track"


@pytest.mark.parametrize(
    "preferred,expected_link",
    [
        pytest.param("spotify", ("spotify", "s1", _SPOTIFY_TRACK), id="preferred_row_supplies_the_link"),
        pytest.param(None, ("deezer", "d1", "https://deezer.example/track"), id="no_preference_is_a_no_op"),
    ],
)
async def test_preferred_catalog_relinks_the_winner_and_keeps_its_clip(
    monkeypatch, preferred, expected_link
):
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate(
            "deezer", "d1", "Creep",
            preview_url=_DEEZER_CLIP, external_url="https://deezer.example/track",
        )]),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "spotify",
        _adapter_for([_candidate(
            "spotify", "s1", "Creep", preview_url=None, external_url=_SPOTIFY_TRACK,
        )]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Creep")],
        ["deezer", "spotify"],
        preferred=preferred,
    )

    (delivered,) = batch.candidates
    assert (delivered.source, delivered.source_id, delivered.external_url) == expected_link
    assert delivered.preview_url == _DEEZER_CLIP


async def test_preferred_row_for_another_track_key_does_not_relink(monkeypatch):
    """Two prefix-tier rows match the proposal but carry different track keys:
    the preferred one is another track, so the winner keeps its own link."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate(
            "deezer", "d1", "Idioteque Live", external_url="https://deezer.example/track",
        )]),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "spotify",
        _adapter_for([_candidate(
            "spotify", "s1", "Idioteque Reprise", external_url=_SPOTIFY_TRACK,
        )]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["deezer", "spotify"],
        preferred="spotify",
    )

    (delivered,) = batch.candidates
    assert (delivered.source, delivered.source_id) == ("deezer", "d1")
    assert delivered.external_url == "https://deezer.example/track"


async def test_preview_is_still_borrowed_after_the_relink(monkeypatch):
    """A clip-less winner relinked to a clip-less preferred row still gets the
    Deezer clip: the borrow runs after the relink."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "youtube",
        _adapter_for([_candidate(
            "youtube", "y1", "Creep",
            preview_url=None, external_url="https://youtube.example/watch",
        )]),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "spotify",
        _adapter_for([_candidate(
            "spotify", "s1", "Creep", preview_url=None, external_url=_SPOTIFY_TRACK,
        )]),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate("deezer", "d1", "Creep", preview_url=_DEEZER_CLIP)]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Creep")],
        ["youtube", "spotify", "deezer"],
        preferred="spotify",
    )

    (delivered,) = batch.candidates
    assert (delivered.source, delivered.source_id, delivered.external_url) == (
        "spotify", "s1", _SPOTIFY_TRACK
    )
    assert delivered.preview_url == _DEEZER_CLIP


# --- verification losses on the more_by path ----------------------------------


async def test_prefix_tier_fires_for_a_cross_script_artist(monkeypatch):
    """Artist identity is one judgement for every title tier, so a romanized
    credit does not make the exact and prefix title tiers unreachable, and
    tier ordering survives that widening: an exact row is still authoritative
    over a prefix row under the same cross-script artist."""
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for(
            [_candidate("itunes", "1", "Misery Business", artist="Tokyo Tefutefu")]
        ),
    )
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", _empty_adapter)

    prefix_only = await verify_proposals(
        [ProposedTrack(artist="TOKYOてふてふ", title="Misery")],
        ["itunes", "deezer"],
    )

    assert prefix_only.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    assert prefix_only.resolved_tiers == {"prefix": 1}
    assert [c.title for c in prefix_only.candidates] == ["Misery Business"]

    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for(
            [
                _candidate(
                    "itunes", "prefix-row", "Misery Business", artist="Tokyo Tefutefu"
                ),
                _candidate("itunes", "exact-row", "Misery", artist="Tokyo Tefutefu"),
            ]
        ),
    )

    both_rows = await verify_proposals(
        [ProposedTrack(artist="TOKYOてふてふ", title="Misery")],
        ["itunes", "deezer"],
    )

    assert both_rows.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    assert both_rows.resolved_tiers == {"exact": 1}
    assert [c.source_id for c in both_rows.candidates] == ["exact-row"]


async def test_one_title_under_two_artist_spellings_is_not_ambiguous(monkeypatch):
    """Two providers answering with the SAME title under two spellings of one
    artist are one track; gates forced True so this pins the contest key shape,
    not romanizer dictionary data."""
    monkeypatch.setattr(catalog_verifier, "_loose_equal", lambda _a, _b: True)
    monkeypatch.setattr(catalog_verifier, "_opposite_scripts", lambda _a, _b: True)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "1", "时", artist="Natsume")]),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate("deezer", "2", "时", artist="夏目")]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Natsume", title="Shi")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(strict_resolved=1)
    assert batch.resolved_tiers == {"loose": 1}
    assert [candidate.source_id for candidate in batch.candidates] == ["1"]


async def test_two_colliding_artists_with_one_exact_title_are_ambiguous(monkeypatch):
    """Two DIFFERENT native artists whose romanization collides answer with the
    exact title: nothing anchors either, so the tier must not short-circuit and
    hand provider order the choice. Gates forced True to pin the contest shape."""
    monkeypatch.setattr(catalog_verifier, "_loose_equal", lambda _a, _b: True)
    monkeypatch.setattr(catalog_verifier, "_opposite_scripts", lambda _a, _b: True)
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "itunes",
        _adapter_for([_candidate("itunes", "1", "Shi", artist="夏目")]),
    )
    monkeypatch.setitem(
        catalog_verifier._SEARCH_ADAPTERS,
        "deezer",
        _adapter_for([_candidate("deezer", "2", "Shi", artist="奈津目")]),
    )

    batch = await verify_proposals(
        [ProposedTrack(artist="Natsume", title="Shi")],
        ["itunes", "deezer"],
    )

    assert batch.counts == catalog_verifier.VerificationCounts(ambiguous=1)
    assert batch.candidates == []


async def test_storefront_hint_reaches_only_the_itunes_adapter_and_counts_a_dead_hint(
    monkeypatch,
):
    """The storefront hint and its dead-hint callback bind onto the iTunes
    adapter alone (other providers keep the two-argument contract), and a
    hint the adapter swallows is only visible through that callback."""
    itunes_calls: list[tuple[str, int, str | None, bool]] = []
    deezer_calls: list[tuple[str, int]] = []

    async def itunes_adapter(query: str, limit: int, country=None, on_hint_failure=None):
        itunes_calls.append((query, limit, country, callable(on_hint_failure)))
        return []

    async def deezer_adapter(query: str, limit: int):
        deezer_calls.append((query, limit))
        return []

    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "itunes", itunes_adapter)
    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "deezer", deezer_adapter)

    await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes", "deezer"],
        storefront_country="JP",
    )

    assert itunes_calls == [("Radiohead Idioteque", 5, "JP", True)]
    assert deezer_calls == [("Radiohead Idioteque", 5)]

    async def failing_itunes_adapter(
        query: str, limit: int, country=None, on_hint_failure=None
    ):
        on_hint_failure()
        return []

    monkeypatch.setitem(catalog_verifier._SEARCH_ADAPTERS, "itunes", failing_itunes_adapter)

    batch = await verify_proposals(
        [ProposedTrack(artist="Radiohead", title="Idioteque")],
        ["itunes"],
        storefront_country="JP",
    )

    assert batch.counts == catalog_verifier.VerificationCounts(
        hallucinated=1, itunes_storefront_failed=1
    )
