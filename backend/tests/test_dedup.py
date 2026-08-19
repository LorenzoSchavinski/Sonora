"""In-batch dedup identity (app/services/dedup.py).

The §0 keys stay exact on disk, so two providers spelling one track in two
scripts hand the batch two keys. Grouping has to close that gap here — the
dedup output is what gets selected, delivered and persisted, so a miss means
the same track ships (and is remembered) twice.

It has to close it without OVERreaching: a romanized spelling must not become a
bridge between two native titles that merely read alike. Those cases go through
the `_alias` seam, for the reason given in tests/test_alias_index.py — which
strings collide is pykakasi/pypinyin dictionary data, not behaviour of ours.
"""
import pytest

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.services.dedup import dedup_and_merge


class _CollidingTrackIndex(TrackAliasIndex):
    """Every key romanizes onto one alias — worst case for the gate."""

    _alias = staticmethod(lambda key: ("natsume", "shi"))


@pytest.fixture
def colliding_romanization(monkeypatch):
    """Make the batch index read every candidate as the same romanization."""
    monkeypatch.setattr(
        "app.services.dedup.TrackAliasIndex", _CollidingTrackIndex
    )


def _candidate(source: str, source_id: str, artist: str, title: str, **fields):
    return CandidateTrack(
        source=source, source_id=source_id, artist=artist, title=title, **fields
    )


def test_one_track_spelled_two_ways_merges_into_one_row():
    native = _candidate(
        "deezer", "1", "TOKYOてふてふ", "Misery",
        preview_url="https://example.test/preview.mp3",
    )
    romanized = _candidate("itunes", "2", "Tokyo Tefutefu", "Misery")

    merged = dedup_and_merge([native, romanized], "itunes")

    assert len(merged) == 1
    assert merged[0] is romanized               # preferred catalog wins the row
    assert merged[0].alt_sources == ["deezer"]
    assert merged[0].preview_url == "https://example.test/preview.mp3"


def test_distinct_tracks_by_one_artist_stay_separate():
    merged = dedup_and_merge(
        [
            _candidate("itunes", "1", "Radiohead", "Creep"),
            _candidate("itunes", "2", "Radiohead", "Bones"),
        ],
        "itunes",
    )

    assert [c.title for c in merged] == ["Creep", "Bones"]


def test_a_romanized_row_does_not_bridge_two_natives_that_read_alike(
    colliding_romanization,
):
    """The ordering that used to merge them: the romanized spelling arrives
    first, so grouping it as we went would leave it the only key on file and
    every native would fold onto it, one plausible-looking pair at a time."""
    merged = dedup_and_merge(
        [
            _candidate("itunes", "1", "Natsume", "Shi"),
            _candidate("deezer", "2", "夏目", "时"),
            _candidate("deezer", "3", "夏目", "十"),
        ],
        "itunes",
    )

    assert [c.title for c in merged] == ["Shi", "时", "十"]
    assert all(c.alt_sources == [] for c in merged)


def test_a_romanized_row_still_merges_with_the_one_native_it_names(
    colliding_romanization,
):
    """Same ordering, nothing else contesting the romanization: still one row."""
    merged = dedup_and_merge(
        [
            _candidate("itunes", "1", "Natsume", "Shi"),
            _candidate("deezer", "2", "夏目", "时"),
        ],
        "itunes",
    )

    assert len(merged) == 1
    assert merged[0].source == "itunes"
    assert merged[0].alt_sources == ["deezer"]


def test_version_qualifiers_still_collapse_onto_one_track():
    merged = dedup_and_merge(
        [
            _candidate("deezer", "1", "Radiohead", "Creep"),
            _candidate("itunes", "2", "Radiohead", "Creep (Remastered 2011)"),
        ],
        "itunes",
    )

    assert len(merged) == 1
    assert merged[0].alt_sources == ["deezer"]
