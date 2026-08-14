"""Cutover coverage: the pipeline reads memory tables, not profile.recent_recs."""
from datetime import datetime, timedelta, timezone

from app.catalog.search.candidate import CandidateTrack
from app.models.feedback import Feedback
from app.models.profile import UserProfile
from app.models.recommendation import Recommendation
from app.services.memory_service import MemoryService
from app.services.recommendation_service import _filter_blocked

SESSION = "cutover-session"


def _candidate(artist: str, title: str) -> CandidateTrack:
    return CandidateTrack(source="deezer", source_id=f"{artist}:{title}", title=title, artist=artist)


async def _profile(db) -> UserProfile:
    profile = UserProfile(session_id=SESSION, profile_text="likes shoegaze")
    db.add(profile)
    await db.flush()
    return profile


async def test_blocklist_filters_seen_and_rejected_candidates(db):
    profile = await _profile(db)
    svc = MemoryService(db)
    await svc.add_seen_tracks(
        SESSION, [{"title": "Seen Song", "artist": "Seen Artist"}], source="playlist_import"
    )
    # Rejected long ago: past the decay window, kept by the feedback rule.
    rejected = Recommendation(
        session_id=SESSION,
        source="deezer", title="Hated Song", artist="Hated Artist",
        title_key="hated song", artist_key="hated artist",
        external_url="https://example.com/t",
        created_at=datetime.now(timezone.utc) - timedelta(days=720),
    )
    db.add(rejected)
    await db.flush()
    db.add(Feedback(session_id=SESSION, recommendation_id=rejected.id, sentiment="negative"))
    await db.flush()

    candidates = [
        _candidate("Seen Artist", "Seen Song (Remastered 2011)"),  # qualifier variant
        _candidate("Hated Artist", "Hated Song"),
        _candidate("Fresh Artist", "Fresh Song"),
    ]
    kept, dropped = _filter_blocked(candidates, await svc.active_blocklist(SESSION))

    assert dropped == 2
    assert [c.artist for c in kept] == ["Fresh Artist"]


async def test_filter_blocked_is_a_noop_without_blocklist(db):
    candidates = [_candidate("Artist", "Song")]
    assert _filter_blocked(candidates, set()) == (candidates, 0)


async def test_recent_recommendation_labels_are_newest_first(db):
    svc = MemoryService(db)
    for i in range(3):
        await svc.save_assistant_message(
            SESSION, "reply", [{"title": f"Song {i}", "artist": "Artist", "source": "deezer"}]
        )
    await svc.save_assistant_message(
        "other-session", "reply", [{"title": "Foreign", "artist": "Artist", "source": "deezer"}]
    )

    assert await svc.recent_recommendation_labels(SESSION) == [
        "Artist — Song 2",
        "Artist — Song 1",
        "Artist — Song 0",
    ]
    assert await svc.recent_recommendation_labels(SESSION, limit=2) == [
        "Artist — Song 2",
        "Artist — Song 1",
    ]


async def test_playlist_import_track_shape_is_stored(db):
    """The dicts extract_tracks_from_playlist yields feed add_seen_tracks as-is."""
    tracks = [
        {"title": "Song A", "artist": "Artist A", "album": "Album A", "deezer_album_id": "42"},
        {"title": "Song B", "artist": "Artist B", "album": None, "genres": ["rock"]},
    ]
    svc = MemoryService(db)
    assert await svc.add_seen_tracks(SESSION, tracks, source="playlist_import") == 2
    assert ("artist a", "song a") in await svc.active_blocklist(SESSION)
