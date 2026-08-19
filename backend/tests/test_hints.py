"""Hint fan-out timeout visibility (§6.2): a fan-out that misses its budget
must both note `hints_timeout` in `degraded` and log a warning naming the
budget and how many tasks were still pending.
"""
import asyncio
import logging

import pytest

from app.catalog.alias_index import ArtistAliasIndex
from app.catalog.text_normalize import normalize_dedup_key
from app.services.constraints import hints
from app.services.constraints.model import ResolvedArtist


def _seed(artist_id: int = 1) -> ResolvedArtist:
    return ResolvedArtist(query="Radiohead", resolved=True, artist_id=artist_id, canonical_name="Radiohead")


# Three artist spellings on one romanization, forced through the `_alias` seam
# for the reason given in tests/test_alias_index.py: which strings collide is
# pykakasi/pypinyin dictionary data, not behaviour of ours.
_COLLIDING_ARTISTS = {
    normalize_dedup_key(name): "natsume" for name in ("Natsume", "夏目", "奈津目")
}


class _CollidingArtistIndex(ArtistAliasIndex):
    _alias = staticmethod(lambda key: _COLLIDING_ARTISTS.get(key, key))


@pytest.fixture
def colliding_romanization(monkeypatch):
    monkeypatch.setattr(hints, "ArtistAliasIndex", _CollidingArtistIndex)


async def test_gather_hints_timeout_logs_warning_and_degrades(monkeypatch, caplog):
    async def slow_neighbors(artist_id, min_shared=2, limit=12):
        await asyncio.sleep(0.3)
        return []

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", slow_neighbors)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fast_empty)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    degraded: list[str] = []
    with caplog.at_level(logging.WARNING, logger="app.services.constraints.hints"):
        await hints.gather_hints([_seed()], "sess", set(), degraded, budget=0.05)

    assert "hints_timeout" in degraded
    assert "0.1s" in caplog.text  # actual `budget` param (rounded), not HINT_BUDGET_S
    assert "1/4" in caplog.text  # one of the four fan-out tasks still pending


async def test_gather_hints_within_budget_has_no_timeout(monkeypatch, caplog):
    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fast_empty)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    degraded: list[str] = []
    with caplog.at_level(logging.WARNING, logger="app.services.constraints.hints"):
        await hints.gather_hints([_seed()], "sess", set(), degraded, budget=0.3)

    assert degraded == []
    assert caplog.text == ""


async def test_name_keyed_sources_retry_with_the_romanized_query(monkeypatch):
    """Last.fm and Deezer file the native-script and romanized spellings as
    different artists, so an empty answer under MB's canonical name is retried
    once under the planner's original string (§5.1 grounding, lookup_retry)."""
    similar_calls, related_calls = [], []

    async def fake_similar(name, limit=10):
        similar_calls.append(name)
        return ["Yorushika"] if name == "TOKYO TEFUTEFU" else []

    async def fake_related(name, limit=10):
        related_calls.append(name)
        return ["Zutomayo"] if name == "TOKYO TEFUTEFU" else []

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fake_related)

    seed = ResolvedArtist(
        query="TOKYO TEFUTEFU", resolved=True, artist_id=1,
        canonical_name="TOKYOてふてふ",
    )
    degraded: list[str] = []
    result = await hints.gather_hints([seed], "sess", set(), degraded, budget=0.3)

    assert {name for hint in result for name in hint.names} == {"Yorushika", "Zutomayo"}
    assert similar_calls == ["TOKYOてふてふ", "TOKYO TEFUTEFU"]
    assert related_calls == ["TOKYOてふてふ", "TOKYO TEFUTEFU"]
    assert degraded == []


async def test_name_keyed_sources_do_not_retry_after_a_hit(monkeypatch):
    calls = []

    async def fake_similar(name, limit=10):
        calls.append(name)
        return ["Yorushika"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    seed = ResolvedArtist(
        query="TOKYO TEFUTEFU", resolved=True, artist_id=1,
        canonical_name="TOKYOてふてふ",
    )
    await hints.gather_hints([seed], "sess", set(), [], budget=0.3)

    assert calls == ["TOKYOてふてふ"]


async def test_name_keyed_sources_do_not_retry_a_latin_only_difference(monkeypatch):
    """MB canonicalized within one script. Last.fm and Deezer resolve both
    Latin spellings to the same artist, so the empty answer is final — the
    retry is gated on the scripts being opposite, not on the strings differing."""
    calls = []

    async def fake_similar(name, limit=10):
        calls.append(name)
        return []

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    seed = ResolvedArtist(
        query="radiohead", resolved=True, artist_id=1, canonical_name="Radiohead",
    )
    await hints.gather_hints([seed], "sess", set(), [], budget=0.3)

    assert calls == ["Radiohead"]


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
        [_seed()], "sess", {normalize_dedup_key("TOKYOてふてふ")}, [], budget=0.3
    )

    assert [name for hint in result for name in hint.names] == ["Yorushika"]


async def test_one_artist_is_listed_once_across_spellings(monkeypatch):
    """Cross-source dedup is per artist, not per spelling: the second source
    naming the same artist natively must not add a duplicate entry."""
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

    result = await hints.gather_hints([_seed()], "sess", set(), [], budget=0.3)

    assert [name for hint in result for name in hint.names] == ["Tokyo Tefutefu"]


async def test_a_latin_hint_does_not_suppress_two_natives_that_read_alike(
    monkeypatch, colliding_romanization
):
    """The ordering the incremental dedup could not see: the earlier source
    answers romanized, so filtering as we indexed left that spelling the only
    key on file and each native looked like a duplicate of it in turn — two
    distinct artists dropped from the fan-out."""
    async def fake_similar(name, limit=10):
        return ["Natsume"]

    async def fake_related(name, limit=10):
        return ["夏目", "奈津目"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fake_related)

    result = await hints.gather_hints([_seed()], "sess", set(), [], budget=0.3)

    assert {name for hint in result for name in hint.names} == {
        "Natsume", "夏目", "奈津目",
    }


async def test_a_latin_hint_still_dedups_the_one_native_it_names(
    monkeypatch, colliding_romanization
):
    """Same ordering, nothing else contesting the romanization: still one entry,
    kept in the first source that listed the artist."""
    async def fake_similar(name, limit=10):
        return ["Natsume"]

    async def fake_related(name, limit=10):
        return ["夏目"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fake_related)

    result = await hints.gather_hints([_seed()], "sess", set(), [], budget=0.3)

    assert [name for hint in result for name in hint.names] == ["Natsume"]


async def test_a_blocked_latin_artist_does_not_suppress_two_natives_that_read_alike(
    monkeypatch, colliding_romanization
):
    """The block set is a pool, not a population: it holds one key per
    romanization however many hints arrive, so a hint-blind index gave each
    native a one-member bucket and dropped both on one exclusion."""
    async def fake_similar(name, limit=10):
        return ["夏目", "奈津目"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    result = await hints.gather_hints(
        [_seed()], "sess", {normalize_dedup_key("Natsume")}, [], budget=0.3
    )

    assert {name for hint in result for name in hint.names} == {"夏目", "奈津目"}


async def test_a_blocked_latin_artist_still_suppresses_the_one_native_it_names(
    monkeypatch, colliding_romanization
):
    async def fake_similar(name, limit=10):
        return ["夏目", "Yorushika"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    result = await hints.gather_hints(
        [_seed()], "sess", {normalize_dedup_key("Natsume")}, [], budget=0.3
    )

    assert [name for hint in result for name in hint.names] == ["Yorushika"]


async def test_gather_hints_logs_resolved_names_on_success(monkeypatch, caplog):
    async def fake_similar(name):
        return ["Thom Yorke"]

    async def fast_empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", fast_empty)
    monkeypatch.setattr(hints, "artist_relationships", fast_empty)
    monkeypatch.setattr(hints, "similar_artists", fake_similar)
    monkeypatch.setattr(hints, "related_artists", fast_empty)

    degraded: list[str] = []
    with caplog.at_level(logging.DEBUG, logger="app.services.constraints.hints"):
        result = await hints.gather_hints([_seed()], "sess", set(), degraded, budget=0.3)

    assert result
    assert "hint fan-out resolved 1 source(s)" in caplog.text
    assert "lastfm_similar=" in caplog.text
    assert "Thom Yorke" in caplog.text
