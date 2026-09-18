"""Cutover coverage: the pipeline reads memory tables, not profile.recent_recs."""
from datetime import datetime, timedelta, timezone

from app.catalog.search.candidate import CandidateTrack
from app.models.feedback import Feedback
from app.models.profile import UserProfile
from app.models.recommendation import Recommendation
from app.models.seen_track import SeenTrack
from app.services.memory_service import MemoryService
from app.services.output_validation import RepairedPick
from app.services.recommendation_service import _delivered_track, _filter_blocked
from tests._profile_helpers import ensure_user

SESSION = "cutover-session"


def _candidate(artist: str, title: str) -> CandidateTrack:
    return CandidateTrack(source="deezer", source_id=f"{artist}:{title}", title=title, artist=artist)


async def _profile(db) -> UserProfile:
    await ensure_user(db, SESSION)
    profile = UserProfile(user_id=SESSION, profile_text="likes shoegaze")
    db.add(profile)
    await db.flush()
    return profile


async def test_blocklist_filters_seen_and_rejected_candidates(db):
    profile = await _profile(db)
    svc = MemoryService(db)
    await svc.add_seen_tracks(
        profile.id, [{"title": "Seen Song", "artist": "Seen Artist"}], source="playlist_import"
    )
    # Rejected long ago: past the decay window, kept by the feedback rule.
    rejected = Recommendation(
        profile_id=profile.id,
        source="deezer", title="Hated Song", artist="Hated Artist",
        title_key="hated song", artist_key="hated artist",
        external_url="https://example.com/t",
        created_at=datetime.now(timezone.utc) - timedelta(days=720),
    )
    db.add(rejected)
    await db.flush()
    db.add(Feedback(profile_id=profile.id, recommendation_id=rejected.id, sentiment="negative"))
    await db.flush()

    candidates = [
        _candidate("Seen Artist", "Seen Song (Remastered 2011)"),  # qualifier variant
        _candidate("Hated Artist", "Hated Song"),
        _candidate("Fresh Artist", "Fresh Song"),
    ]
    kept, dropped = _filter_blocked(candidates, await svc.active_blocklist(profile.id))

    assert dropped == 2
    assert [c.artist for c in kept] == ["Fresh Artist"]


async def test_known_history_sources_are_distinct(db):
    profile = await _profile(db)
    now = datetime.now(timezone.utc)
    recent_seen = SeenTrack(
        profile_id=profile.id,
        title="Recent Song",
        artist="Recent Artist",
        title_key="recent song",
        artist_key="recent artist",
        created_at=now,
    )
    decayed_seen = SeenTrack(
        profile_id=profile.id,
        title="Decayed Song",
        artist="Decayed Artist",
        title_key="decayed song",
        artist_key="decayed artist",
        created_at=now - timedelta(days=210),
    )
    rejected = Recommendation(
        profile_id=profile.id,
        source="deezer",
        title="Rejected Song",
        artist="Rejected Artist",
        title_key="rejected song",
        artist_key="rejected artist",
        external_url="https://example.com/rejected",
        created_at=now - timedelta(days=210),
    )
    db.add_all([recent_seen, decayed_seen, rejected])
    await db.flush()
    db.add(Feedback(profile_id=profile.id, recommendation_id=rejected.id, sentiment="negative"))
    await db.flush()

    svc = MemoryService(db)
    persisted = await svc.persisted_seen_history(profile.id)
    rejected_history = await svc.rejected_history(profile.id)
    active = await svc.active_blocklist(profile.id)
    recent_key = ("recent artist", "recent song")
    decayed_key = ("decayed artist", "decayed song")
    rejected_key = ("rejected artist", "rejected song")

    # A rejected recommendation remains persisted history evidence; its
    # rejection is a separate permanent delivery source.
    assert persisted == {recent_key, decayed_key, rejected_key}
    assert rejected_history == {rejected_key}
    assert active == {recent_key, rejected_key}

    history_artists = {artist for artist, _title in persisted}
    core_artists = {"core artist"}

    def delivered(artist: str):
        return _delivered_track(
            RepairedPick(_candidate(artist, "New Song"), justification="j"),
            core_artists=core_artists,
            persisted_history_artists=history_artists,
            profile_genres=set(),
        )

    assert delivered("Recent Artist").artist_in_known_history is True
    assert delivered("Decayed Artist").artist_in_known_history is True
    rejected_track = delivered("Rejected Artist")
    assert rejected_track.artist_in_known_history is True
    assert rejected_track.artist_in_profile is False
    core_track = delivered("Core Artist")
    assert core_track.artist_in_known_history is False
    assert core_track.artist_in_profile is True


async def test_recent_recommendation_labels_are_newest_first(db):
    profile = await _profile(db)
    await ensure_user(db, "other-session")
    other = UserProfile(user_id="other-session", profile_text="")
    db.add(other)
    await db.flush()
    svc = MemoryService(db)
    for i in range(3):
        await svc.save_assistant_message(
            profile.id, "reply", [{"title": f"Song {i}", "artist": "Artist", "source": "deezer"}]
        )
    await svc.save_assistant_message(
        other.id, "reply", [{"title": "Foreign", "artist": "Artist", "source": "deezer"}]
    )

    assert await svc.recent_recommendation_labels(profile.id) == [
        "Artist — Song 2",
        "Artist — Song 1",
        "Artist — Song 0",
    ]
    assert await svc.recent_recommendation_labels(profile.id, limit=2) == [
        "Artist — Song 2",
        "Artist — Song 1",
    ]


async def test_playlist_import_track_shape_is_stored(db):
    """The dicts extract_tracks_from_playlist yields feed add_seen_tracks as-is."""
    profile = await _profile(db)
    tracks = [
        {"title": "Song A", "artist": "Artist A", "album": "Album A", "deezer_album_id": "42"},
        {"title": "Song B", "artist": "Artist B", "album": None, "genres": ["rock"]},
    ]
    svc = MemoryService(db)
    assert await svc.add_seen_tracks(profile.id, tracks, source="playlist_import") == 2
    assert ("artist a", "song a") in await svc.active_blocklist(profile.id)
