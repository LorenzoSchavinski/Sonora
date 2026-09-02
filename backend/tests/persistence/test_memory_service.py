from datetime import datetime, timedelta, timezone

from app.catalog.text_normalize import track_key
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


async def test_messages_order_and_limit(db):
    """Recent-message labels come back oldest-to-newest, capped at the limit —
    the order the user sees replayed back in the chat history."""
    svc = MemoryService(db)
    for i in range(6):
        await svc.save_user_message(SESSION, f"msg {i}")
    recent = await svc.get_recent_messages(SESSION, limit=4)
    assert [m.content for m in recent] == ["msg 2", "msg 3", "msg 4", "msg 5"]
    assert await svc.get_recent_messages("empty-session") == []


async def test_blocklist_includes_recent_seen_and_recs(db):
    """A track the user has already seen or been recommended stays off the
    next batch — the "don't repeat yourself" guarantee the user notices."""
    svc = MemoryService(db)
    await svc.add_seen_tracks(SESSION, [_track("Seen Song", "Seen Artist")])
    await svc.save_assistant_message(SESSION, "reply", [_track("Rec Song", "Rec Artist")])
    blocklist = await svc.active_blocklist(SESSION)
    assert ("seen artist", "seen song") in blocklist
    assert ("rec artist", "rec song") in blocklist
    # Other sessions are isolated.
    assert await svc.active_blocklist("other-session") == set()


async def test_negative_feedback_is_permanent(db):
    """A track rejected once stays blocked forever, even past the seen-track
    decay window and even if a later feedback call flips the same row."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("Hated Song", "Hated Artist")]
    )
    rec = recs[0]
    rec.created_at = _old(months=24)
    await db.flush()

    await svc.record_feedback(SESSION, rec.id, "negative")
    feedback = await svc.record_feedback(SESSION, rec.id, "positive")

    assert feedback.sentiment == "negative"
    assert track_key("Hated Artist", "Hated Song") in await svc.active_blocklist(SESSION)
