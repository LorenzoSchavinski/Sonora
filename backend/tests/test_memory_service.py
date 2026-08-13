from datetime import datetime, timedelta, timezone

import pytest

from app.catalog.text_normalize import normalize_dedup_key, track_key
from app.models.recommendation import Recommendation
from app.models.seen_track import SeenTrack
from app.services.memory_service import MemoryService

SESSION = "test-session"


def _track(title: str, artist: str, **extra) -> dict:
    return {
        "title": title,
        "artist": artist,
        "source": "deezer",
        "external_url": "https://example.com/t",
        **extra,
    }


def _old(months: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=months * 30)


async def test_conversation_create_and_reuse(db):
    svc = MemoryService(db)
    first = await svc.get_or_create_conversation(SESSION)
    second = await svc.get_or_create_conversation(SESSION)
    assert first.id == second.id
    other = await svc.get_or_create_conversation("other-session")
    assert other.id != first.id


async def test_messages_order_and_limit(db):
    svc = MemoryService(db)
    for i in range(6):
        await svc.save_user_message(SESSION, f"msg {i}")
    recent = await svc.get_recent_messages(SESSION, limit=4)
    assert [m.content for m in recent] == ["msg 2", "msg 3", "msg 4", "msg 5"]
    assert await svc.get_recent_messages("empty-session") == []


async def test_assistant_message_writes_normalized_recs(db):
    svc = MemoryService(db)
    message, recs = await svc.save_assistant_message(
        SESSION,
        "here you go",
        [_track("Hello, World!", "Café Tacvba", genres=["rock", "latin"])],
    )
    assert message.role == "assistant"
    assert len(recs) == 1
    rec = recs[0]
    assert rec.message_id == message.id
    assert rec.title_key == normalize_dedup_key("Hello, World!") == "hello world"
    assert rec.artist_key == normalize_dedup_key("Café Tacvba") == "cafe tacvba"
    assert rec.genres == '["rock", "latin"]'


async def test_blocklist_includes_recent_seen_and_recs(db):
    svc = MemoryService(db)
    await svc.add_seen_tracks(SESSION, [_track("Seen Song", "Seen Artist")])
    await svc.save_assistant_message(SESSION, "reply", [_track("Rec Song", "Rec Artist")])
    blocklist = await svc.active_blocklist(SESSION)
    assert ("seen artist", "seen song") in blocklist
    assert ("rec artist", "rec song") in blocklist
    # Other sessions are isolated.
    assert await svc.active_blocklist("other-session") == set()


async def test_blocklist_excludes_decayed_entries(db):
    svc = MemoryService(db)
    db.add(
        SeenTrack(
            session_id=SESSION,
            title="Old Seen", artist="Old Artist",
            title_key="old seen", artist_key="old artist",
            created_at=_old(months=7),
        )
    )
    db.add(
        Recommendation(
            session_id=SESSION,
            source="deezer", title="Old Rec", artist="Old Artist",
            title_key="old rec", artist_key="old artist",
            external_url="https://example.com/t",
            created_at=_old(months=7),
        )
    )
    await db.flush()
    blocklist = await svc.active_blocklist(SESSION)
    assert ("old artist", "old seen") not in blocklist
    assert ("old artist", "old rec") not in blocklist


async def test_blocklist_keeps_rejected_forever(db):
    svc = MemoryService(db)
    rec = Recommendation(
        session_id=SESSION,
        source="deezer", title="Hated Song", artist="Hated Artist",
        title_key="hated song", artist_key="hated artist",
        external_url="https://example.com/t",
        created_at=_old(months=24),
    )
    db.add(rec)
    await db.flush()
    await svc.record_feedback(SESSION, rec.id, "negative")
    assert ("hated artist", "hated song") in await svc.active_blocklist(SESSION)


async def test_blocklist_cjk_symmetry(db):
    """TCC1 regression: kyuujitai/full-width stored form must match the
    shinjitai/half-width variant through normalize_dedup_key."""
    svc = MemoryService(db)
    await svc.add_seen_tracks(SESSION, [_track("櫻の詩", "ＹＯＡＳＯＢＩ")])
    blocklist = await svc.active_blocklist(SESSION)
    assert (normalize_dedup_key("YOASOBI"), normalize_dedup_key("桜の詩")) in blocklist


async def test_blocklist_canonical_title_dedup(db):
    """Version qualifiers are stripped before the key, both directions."""
    svc = MemoryService(db)
    await svc.add_seen_tracks(SESSION, [_track("Song (Remastered 2011)", "Artist")])
    await svc.save_assistant_message(SESSION, "reply", [_track("Other - Live", "Artist")])
    blocklist = await svc.active_blocklist(SESSION)
    assert track_key("Artist", "Song") in blocklist
    assert track_key("Artist", "Song [Live] (Deluxe Edition)") in blocklist
    assert track_key("Artist", "Other (feat. Someone)") in blocklist


async def test_blocklist_full_width_qualifier(db):
    """Full-width delimiters strip like ASCII ones — NFKC runs before the
    qualifier match, so the stored and bare forms share one key."""
    svc = MemoryService(db)
    await svc.add_seen_tracks(SESSION, [_track("夜に駆ける（Remastered 2019）", "YOASOBI")])
    blocklist = await svc.active_blocklist(SESSION)
    assert track_key("YOASOBI", "夜に駆ける") in blocklist
    assert track_key("YOASOBI", "夜に駆ける（Remastered 2019）") in blocklist


async def test_blocklist_keeps_intra_word_hyphen(db):
    """The dash arm needs whitespace before the dash, so "Semi-Live" keeps
    its suffix and stays distinct from "Semi"."""
    svc = MemoryService(db)
    await svc.add_seen_tracks(SESSION, [_track("Semi-Live", "Artist")])
    blocklist = await svc.active_blocklist(SESSION)
    assert track_key("Artist", "Semi-Live") in blocklist
    assert track_key("Artist", "Semi") not in blocklist


async def test_genres_string_is_rejected(db):
    """A bare string must not iterate into single-character genres."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("Song", "Artist", genres="rock")]
    )
    assert recs[0].genres == "[]"


async def test_feedback_rejects_unknown_sentiment(db):
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(SESSION, "reply", [_track("Song", "Artist")])
    with pytest.raises(ValueError):
        await svc.record_feedback(SESSION, recs[0].id, "banana")


async def test_blocklist_feedback_is_session_scoped(db):
    svc = MemoryService(db)
    _, recs_a = await svc.save_assistant_message(SESSION, "reply", [_track("Song A", "Artist")])
    _, recs_b = await svc.save_assistant_message("session-b", "reply", [_track("Song B", "Artist")])
    # Session B rejects its own rec, and also files a verdict against A's rec.
    await svc.record_feedback("session-b", recs_b[0].id, "negative")
    await svc.record_feedback("session-b", recs_a[0].id, "negative")
    # Age both recs out of the decay window so only rejection can keep them.
    for rec in (recs_a[0], recs_b[0]):
        rec.created_at = _old(months=24)
    await db.flush()

    blocklist = await svc.active_blocklist(SESSION)
    assert ("artist", "song b") not in blocklist
    assert ("artist", "song a") not in blocklist


async def test_blocklist_empty_key_guard(db):
    svc = MemoryService(db)
    # Punctuation-only fields normalize to "" — must never enter the blocklist.
    assert await svc.add_seen_tracks(SESSION, [_track("!!!", "???")]) == 0
    # A single missing side is just as unusable as both missing.
    assert await svc.add_seen_tracks(SESSION, [_track("!!!", "Artist")]) == 0
    db.add(
        Recommendation(
            session_id=SESSION,
            source="deezer", title="", artist="Artist",
            title_key="", artist_key="artist",
            external_url="https://example.com/t",
        )
    )
    await db.flush()
    blocklist = await svc.active_blocklist(SESSION)
    assert ("", "") not in blocklist
    assert ("artist", "") not in blocklist


async def test_add_seen_tracks_skips_duplicates(db):
    svc = MemoryService(db)
    tracks = [
        _track("Song A", "Artist"),
        _track("song a!", "ARTIST"),  # in-batch duplicate after normalization
        _track("Song B", "Artist"),
    ]
    assert await svc.add_seen_tracks(SESSION, tracks) == 2
    # Re-import of already-stored tracks adds nothing.
    assert await svc.add_seen_tracks(SESSION, tracks) == 0


async def test_exposure_windows(db):
    svc = MemoryService(db)
    await svc.save_assistant_message(
        SESSION,
        "reply",
        [
            _track("Song A", "Artist X", genres=["rock"]),
            _track("Song B", "Artist X", genres=["rock", "shoegaze"]),
        ],
    )
    db.add(
        Recommendation(
            session_id=SESSION,
            source="deezer", title="Ancient", artist="Artist X",
            title_key="ancient", artist_key="artist x",
            external_url="https://example.com/t",
            genres='["rock"]',
            created_at=datetime.now(timezone.utc) - timedelta(days=120),
        )
    )
    await db.flush()
    assert await svc.artist_exposure(SESSION) == {"artist x": 2}
    assert await svc.genre_exposure(SESSION) == {"rock": 2, "shoegaze": 1}


async def test_genre_exposure_survives_malformed_rows(db):
    svc = MemoryService(db)
    # Genres are sanitized on write: non-strings dropped, lowercased, deduped.
    await svc.save_assistant_message(
        SESSION, "reply", [_track("Song", "Artist", genres=["Rock", " rock ", 7, None, ""])]
    )
    db.add(
        Recommendation(
            session_id=SESSION,
            source="deezer", title="Broken", artist="Artist",
            title_key="broken", artist_key="artist",
            external_url="https://example.com/t",
            genres="not json",
        )
    )
    await db.flush()
    assert await svc.genre_exposure(SESSION) == {"rock": 1}


async def test_feedback_upsert(db):
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(SESSION, "reply", [_track("Song", "Artist")])
    rec_id = recs[0].id
    first = await svc.record_feedback(SESSION, rec_id, "positive", "nice")
    second = await svc.record_feedback(SESSION, rec_id, "negative", "changed my mind")
    assert second.id == first.id
    assert second.sentiment == "negative"
    assert second.comment == "changed my mind"
