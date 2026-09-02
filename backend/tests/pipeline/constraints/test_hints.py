"""Hint fan-out cross-script dedup and hang visibility: a source hanging past
the caller's guard is cancelled, the answering sources still produce hints, and
the turn carries one `builder_timeout` note for the breach.
"""
import asyncio

import pytest

from app.catalog.text_normalize import normalize_dedup_key
from app.services.constraints import hints
from app.services.constraints.model import ResolvedArtist

# Stand-in for builder._HANG_GUARD_S where the test is not about the guard:
# wide enough that no fake source here can reach it.
_GUARD_S = 5.0


def _seed(artist_id: int = 1) -> ResolvedArtist:
    return ResolvedArtist(query="Radiohead", resolved=True, artist_id=artist_id, canonical_name="Radiohead")


async def test_a_hung_source_is_cancelled_and_the_others_still_answer(monkeypatch):
    """Hints are best-effort, so one dead source costs only its own names, and
    `builder_timeout` is what records that the guard fired."""
    async def slow_neighbors(artist_id, min_shared=2, limit=12):
        await asyncio.sleep(0.3)
        return [{"name": "never arrives", "artist_id": 2, "overlap": 2}]

    async def fake_similar(name, limit=10):
        return ["Thom Yorke"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", slow_neighbors)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    degraded: list[str] = []
    result = await hints.gather_hints(
        [_seed()], "sess", set(), degraded, hang_guard_s=0.05
    )

    assert [name for hint in result for name in hint.names] == ["Thom Yorke"]
    assert degraded == ["builder_timeout"]  # no hint_failed: nothing failed


@pytest.mark.parametrize(
    "canonical_name,fake_calls_and_result",
    [
        pytest.param(
            "TOKYOてふてふ",
            # Last.fm and Deezer file native and romanized spellings as
            # different artists, so an empty answer under MB's canonical name
            # is retried once under the planner's original string. Checked on
            # both name-keyed sources since each retries independently.
            {
                "similar": lambda name: ["Yorushika"] if name == "TOKYO TEFUTEFU" else [],
                "related": lambda name: ["Zutomayo"] if name == "TOKYO TEFUTEFU" else [],
                "expected_similar_calls": ["TOKYOてふてふ", "TOKYO TEFUTEFU"],
                "expected_related_calls": ["TOKYOてふてふ", "TOKYO TEFUTEFU"],
                "expected_names": {"Yorushika", "Zutomayo"},
            },
            id="retry_with_the_romanized_query",
        ),
        pytest.param(
            "TOKYOてふてふ",
            {
                "similar": lambda name: ["Yorushika"],
                "related": lambda name: [],
                "expected_similar_calls": ["TOKYOてふてふ"],  # no retry after a hit
                "expected_related_calls": ["TOKYOてふてふ", "TOKYO TEFUTEFU"],
                "expected_names": {"Yorushika"},
            },
            id="do_not_retry_after_a_hit",
        ),
        pytest.param(
            # The retry is gated on opposite scripts rather than differing
            # strings, so two Latin spellings make the empty answer final.
            "Radiohead",
            {
                "similar": lambda name: [],
                "related": lambda name: [],
                "expected_similar_calls": ["Radiohead"],
                "expected_related_calls": ["Radiohead"],
                "expected_names": set(),
            },
            id="do_not_retry_a_latin_only_difference",
        ),
    ],
)
async def test_name_keyed_source_retry_is_gated_on_script(
    monkeypatch, canonical_name, fake_calls_and_result
):
    similar_calls, related_calls = [], []

    async def fake_similar(name, limit=10):
        similar_calls.append(name)
        return fake_calls_and_result["similar"](name)

    async def fake_related(name, limit=10):
        related_calls.append(name)
        return fake_calls_and_result["related"](name)

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fake_related)

    seed = ResolvedArtist(
        query="TOKYO TEFUTEFU" if canonical_name != "Radiohead" else "radiohead",
        resolved=True, artist_id=1, canonical_name=canonical_name,
    )
    degraded: list[str] = []
    result = await hints.gather_hints(
        [seed], "sess", set(), degraded, hang_guard_s=_GUARD_S
    )

    assert {name for hint in result for name in hint.names} == (
        fake_calls_and_result["expected_names"]
    )
    assert similar_calls == fake_calls_and_result["expected_similar_calls"]
    assert related_calls == fake_calls_and_result["expected_related_calls"]
    assert degraded == []


async def test_blocked_artist_is_not_reintroduced_in_the_other_script(monkeypatch):
    """A hint source answering in the other script than the block set would
    otherwise hand the proposer an artist the builder just excluded."""
    async def fake_similar(name, limit=10):
        return ["Tokyo Tefutefu", "Yorushika"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    result = await hints.gather_hints(
        [_seed()], "sess", {normalize_dedup_key("TOKYOてふてふ")}, [],
        hang_guard_s=_GUARD_S,
    )

    assert [name for hint in result for name in hint.names] == ["Yorushika"]


async def test_one_artist_is_listed_once_across_spellings(monkeypatch):
    """Cross-source dedup is per artist, not per spelling, so a native repeat
    adds no second entry."""
    async def fake_similar(name, limit=10):
        return ["Tokyo Tefutefu"]

    async def fake_related(name, limit=10):
        return ["TOKYOてふてふ"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fake_related)

    result = await hints.gather_hints(
        [_seed()], "sess", set(), [], hang_guard_s=_GUARD_S
    )

    assert [name for hint in result for name in hint.names] == ["Tokyo Tefutefu"]


