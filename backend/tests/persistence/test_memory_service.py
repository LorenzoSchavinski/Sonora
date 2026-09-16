from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.catalog.text_normalize import track_key
from app.models.feedback import Feedback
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


async def test_recent_recommendations_come_back_newest_first_and_capped(db):
    """The pool a verdict named in chat resolves against: this session's latest
    picks, newest first, carrying what a verdict is written against."""
    svc = MemoryService(db)
    first_reply, first_recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("First Song", "First Artist")]
    )
    second_reply, second_recs = await svc.save_assistant_message(
        SESSION,
        "reply",
        [
            _track("Second Song", "Second Artist"),
            _track("Third Song", "Third Artist"),
        ],
    )
    await svc.save_assistant_message(
        "other-session", "reply", [_track("Their Song", "Their Artist")]
    )

    recent = await svc.recent_recommendations(SESSION, 10)

    assert [(r.artist, r.title) for r in recent] == [
        ("Third Artist", "Third Song"),
        ("Second Artist", "Second Song"),
        ("First Artist", "First Song"),
    ]
    assert [r.id for r in recent] == [
        second_recs[1].id,
        second_recs[0].id,
        first_recs[0].id,
    ]
    assert [r.message_id for r in recent] == [second_reply.id, second_reply.id, first_reply.id]
    assert [r.title for r in await svc.recent_recommendations(SESSION, 1)] == ["Third Song"]
    assert await svc.recent_recommendations("empty-session", 10) == ()


async def test_positive_feedback_lifts_an_earlier_rejection(db):
    """The user changed their mind: a later thumbs-up releases the track from
    the rejection block, even though the recommendation is past decay."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("Hated Song", "Hated Artist")]
    )
    rec = recs[0]
    rec.created_at = _old(months=24)
    await db.flush()

    await svc.record_feedback(SESSION, rec.id, "negative")
    feedback = await svc.record_feedback(SESSION, rec.id, "positive")

    assert feedback.sentiment == "positive"
    key = track_key("Hated Artist", "Hated Song")
    assert key not in await svc.rejected_history(SESSION)
    assert key not in await svc.active_blocklist(SESSION)


async def test_negative_feedback_blocks_a_previously_liked_track(db):
    """The flip the other way: a thumbs-down over an earlier thumbs-up rejects
    the track for good, past the seen-track decay window."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("Soured Song", "Soured Artist")]
    )
    rec = recs[0]
    rec.created_at = _old(months=24)
    await db.flush()

    await svc.record_feedback(SESSION, rec.id, "positive")
    feedback = await svc.record_feedback(SESSION, rec.id, "negative")

    assert feedback.sentiment == "negative"
    assert track_key("Soured Artist", "Soured Song") in await svc.active_blocklist(SESSION)


async def test_artist_sentiments_net_per_artist_within_the_session(db):
    """Every verdict on an artist stacks into one net score the ranker nudges
    with, and another session's ratings never leak into it."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION,
        "reply",
        [
            _track("A One", "Artist A"),
            _track("A Two", "Artist A"),
            _track("B One", "Artist B"),
        ],
    )
    await svc.record_feedback(SESSION, recs[0].id, "positive")
    await svc.record_feedback(SESSION, recs[1].id, "positive")
    await svc.record_feedback(SESSION, recs[2].id, "negative")

    _, other_recs = await svc.save_assistant_message(
        "other-session", "reply", [_track("A Three", "Artist A")]
    )
    await svc.record_feedback("other-session", other_recs[0].id, "negative")

    assert await svc.artist_sentiments(SESSION) == {"artist a": 2, "artist b": -1}
    assert await svc.artist_sentiments("other-session") == {"artist a": -1}


async def test_the_sentiment_check_refuses_an_unknown_verdict(db):
    """The table itself holds the vocabulary, not only record_feedback."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(SESSION, "reply", [_track("Song", "Artist")])
    db.add(Feedback(session_id=SESSION, recommendation_id=recs[0].id, sentiment="mixed"))

    with pytest.raises(IntegrityError):
        await db.flush()


async def test_feedback_reads_skip_verdicts_outside_the_vocabulary(db):
    """The reads key on the vocabulary too, so a row that slipped past the
    CHECK counts nowhere rather than as a dislike."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("Good Song", "Artist A"), _track("Odd Song", "Artist A")]
    )
    await svc.record_feedback(SESSION, recs[0].id, "positive")
    # Lifted on this connection only, to plant the row the CHECK refuses.
    await db.execute(text("PRAGMA ignore_check_constraints = ON"))
    db.add(Feedback(session_id=SESSION, recommendation_id=recs[1].id, sentiment="mixed"))
    await db.flush()

    assert await svc.artist_sentiments(SESSION) == {"artist a": 1}
    assert await svc.feedback_tracks_since(SESSION, None) == (["Artist A — Good Song"], [])
    assert await svc.feedback_count_since(SESSION, None) == 1


async def test_feedback_count_since_windows_on_the_cutoff_and_the_session(db):
    """Only verdicts recorded after the cutoff, and never another session's."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("Old Song", "Old Artist"), _track("New Song", "New Artist")]
    )
    old = await svc.record_feedback(SESSION, recs[0].id, "positive")
    old.created_at = _old(months=3)
    await svc.record_feedback(SESSION, recs[1].id, "negative")
    _, other_recs = await svc.save_assistant_message(
        "other-session", "reply", [_track("Other Song", "Other Artist")]
    )
    await svc.record_feedback("other-session", other_recs[0].id, "positive")
    await db.flush()

    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    assert await svc.feedback_count_since(SESSION, None) == 2
    assert await svc.feedback_count_since(SESSION, cutoff) == 1
    assert await svc.feedback_count_since("empty-session", None) == 0


async def test_feedback_tracks_since_splits_the_verdicts_newest_first(db):
    """Each side is its own newest-first capped list, with genres inline."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION,
        "reply",
        [
            _track("First Like", "Liked Artist", genres=["Jazz", "Bebop"]),
            _track("Second Like", "Liked Artist"),
            _track("A Dislike", "Hated Artist", genres=["pagode"]),
        ],
    )
    for rec, sentiment in zip(recs, ("positive", "positive", "negative")):
        await svc.record_feedback(SESSION, rec.id, sentiment)
    _, other_recs = await svc.save_assistant_message(
        "other-session", "reply", [_track("Other Like", "Other Artist")]
    )
    await svc.record_feedback("other-session", other_recs[0].id, "positive")

    liked, disliked = await svc.feedback_tracks_since(SESSION, None)

    assert liked == [
        "Liked Artist — Second Like",
        "Liked Artist — First Like [jazz, bebop]",
    ]
    assert disliked == ["Hated Artist — A Dislike [pagode]"]
    assert await svc.feedback_tracks_since(SESSION, None, limit=1) == (
        ["Liked Artist — Second Like"],
        ["Hated Artist — A Dislike [pagode]"],
    )


async def test_feedback_tracks_since_drops_verdicts_before_the_cutoff(db):
    """Only what was rated after the last rewrite feeds the next one."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("Old Song", "Old Artist"), _track("New Song", "New Artist")]
    )
    old = await svc.record_feedback(SESSION, recs[0].id, "positive")
    old.created_at = _old(months=3)
    await svc.record_feedback(SESSION, recs[1].id, "positive")
    await db.flush()

    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    liked, disliked = await svc.feedback_tracks_since(SESSION, cutoff)

    assert liked == ["New Artist — New Song"]
    assert disliked == []


async def test_resubmitted_feedback_updates_a_single_row(db):
    """Re-rating the same recommendation overwrites the stored verdict instead
    of stacking a second row behind the unique constraint."""
    svc = MemoryService(db)
    _, recs = await svc.save_assistant_message(
        SESSION, "reply", [_track("Twice Song", "Twice Artist")]
    )
    rec = recs[0]

    await svc.record_feedback(SESSION, rec.id, "positive", comment="first")
    await svc.record_feedback(SESSION, rec.id, "negative", comment="second")

    result = await db.execute(
        select(Feedback).where(
            Feedback.recommendation_id == rec.id,
            Feedback.session_id == SESSION,
        )
    )
    rows = result.scalars().all()
    assert len(rows) == 1
    assert (rows[0].sentiment, rows[0].comment) == ("negative", "second")
