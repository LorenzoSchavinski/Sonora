from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.catalog.text_normalize import track_key
from app.models.feedback import Feedback
from app.services import conversation_service
from app.services.memory_service import MemoryService
from tests._profile_helpers import delivered_reply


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


@pytest.fixture
async def other_profile_id(make_profile):
    return await make_profile("other-session")


@pytest.fixture
async def chat_id(db, profile_id) -> int:
    return (await conversation_service.create_or_reuse_draft(db, profile_id)).id


async def test_messages_are_scoped_to_their_chat_and_capped(db, profile_id, chat_id):
    """Recent messages come back oldest-to-newest within one chat, capped at the
    limit: another chat's turns are not this one's context."""
    svc = MemoryService(db)
    for i in range(6):
        await svc.save_user_message(chat_id, f"msg {i}")
    other_chat = await conversation_service.create_or_reuse_draft(db, profile_id)
    await svc.save_user_message(other_chat.id, "elsewhere")

    recent = await svc.get_recent_messages(profile_id, chat_id, limit=4)

    assert [m.content for m in recent] == ["msg 2", "msg 3", "msg 4", "msg 5"]
    assert await svc.get_recent_messages(999999, chat_id) == []


async def test_blocklist_includes_recent_seen_and_recs(db, profile_id, other_profile_id):
    """A track the user has already seen or been recommended stays off the
    next batch — the "don't repeat yourself" guarantee the user notices."""
    svc = MemoryService(db)
    await svc.add_seen_tracks(profile_id, [_track("Seen Song", "Seen Artist")])
    await delivered_reply(db, profile_id, [_track("Rec Song", "Rec Artist")])
    blocklist = await svc.active_blocklist(profile_id)
    assert ("seen artist", "seen song") in blocklist
    assert ("rec artist", "rec song") in blocklist
    # Other sessions are isolated.
    assert await svc.active_blocklist(other_profile_id) == set()


async def test_a_recommendation_in_another_chat_still_blocks(db, profile_id, chat_id):
    """The blocklist is the whole session's: never recommending a track twice
    holds across chats, even though a verdict can only name one chat's picks."""
    svc = MemoryService(db)
    await delivered_reply(
        db, profile_id, [_track("Elsewhere Song", "Elsewhere Artist")]
    )

    assert track_key("Elsewhere Artist", "Elsewhere Song") in await svc.active_blocklist(
        profile_id
    )
    assert await svc.recent_recommendations(profile_id, chat_id, 10) == ()


async def test_recent_recommendations_come_back_newest_first_and_capped(
    db, profile_id, chat_id, other_profile_id
):
    """The pool a verdict named in chat resolves against: this chat's latest
    picks, newest first, carrying what a verdict is written against."""
    svc = MemoryService(db)
    first_reply, first_recs = await delivered_reply(
        db, profile_id, [_track("First Song", "First Artist")], conversation_id=chat_id
    )
    second_reply, second_recs = await delivered_reply(
        db,
        profile_id,
        [_track("Second Song", "Second Artist"), _track("Third Song", "Third Artist")],
        conversation_id=chat_id,
    )
    await delivered_reply(db, other_profile_id, [_track("Their Song", "Their Artist")])

    recent = await svc.recent_recommendations(profile_id, chat_id, 10)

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
    assert [r.title for r in await svc.recent_recommendations(profile_id, chat_id, 1)] == [
        "Third Song"
    ]
    assert await svc.recent_recommendations(999999, chat_id, 10) == ()


async def test_positive_feedback_lifts_an_earlier_rejection(db, profile_id):
    """The user changed their mind: a later thumbs-up releases the track from
    the rejection block, even though the recommendation is past decay."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(
        db, profile_id, [_track("Hated Song", "Hated Artist")]
    )
    rec = recs[0]
    rec.created_at = _old(months=24)
    await db.flush()

    await svc.record_feedback(profile_id, rec.id, "negative")
    feedback = await svc.record_feedback(profile_id, rec.id, "positive")

    assert feedback.sentiment == "positive"
    key = track_key("Hated Artist", "Hated Song")
    assert key not in await svc.rejected_history(profile_id)
    assert key not in await svc.active_blocklist(profile_id)


async def test_negative_feedback_blocks_a_previously_liked_track(db, profile_id):
    """The flip the other way: a thumbs-down over an earlier thumbs-up rejects
    the track for good, past the seen-track decay window."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(
        db, profile_id, [_track("Soured Song", "Soured Artist")]
    )
    rec = recs[0]
    rec.created_at = _old(months=24)
    await db.flush()

    await svc.record_feedback(profile_id, rec.id, "positive")
    feedback = await svc.record_feedback(profile_id, rec.id, "negative")

    assert feedback.sentiment == "negative"
    assert track_key("Soured Artist", "Soured Song") in await svc.active_blocklist(profile_id)


async def test_artist_sentiments_net_per_artist_within_the_session(db, profile_id, other_profile_id):
    """Every verdict on an artist stacks into one net score the ranker nudges
    with, and another session's ratings never leak into it."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(
        db,
        profile_id,
        [
            _track("A One", "Artist A"),
            _track("A Two", "Artist A"),
            _track("B One", "Artist B"),
        ],
    )
    await svc.record_feedback(profile_id, recs[0].id, "positive")
    await svc.record_feedback(profile_id, recs[1].id, "positive")
    await svc.record_feedback(profile_id, recs[2].id, "negative")

    _, other_recs = await delivered_reply(
        db, other_profile_id, [_track("A Three", "Artist A")]
    )
    await svc.record_feedback(other_profile_id, other_recs[0].id, "negative")

    assert await svc.artist_sentiments(profile_id) == {"artist a": 2, "artist b": -1}
    assert await svc.artist_sentiments(other_profile_id) == {"artist a": -1}


async def test_the_sentiment_check_refuses_an_unknown_verdict(db, profile_id):
    """The table itself holds the vocabulary, not only record_feedback."""
    _, recs = await delivered_reply(db, profile_id, [_track("Song", "Artist")])
    db.add(Feedback(profile_id=profile_id, recommendation_id=recs[0].id, sentiment="mixed"))

    with pytest.raises(IntegrityError):
        await db.flush()


async def test_feedback_reads_skip_verdicts_outside_the_vocabulary(db, profile_id):
    """The reads key on the vocabulary too, so a row that slipped past the
    CHECK counts nowhere rather than as a dislike."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(
        db, profile_id, [_track("Good Song", "Artist A"), _track("Odd Song", "Artist A")]
    )
    await svc.record_feedback(profile_id, recs[0].id, "positive")
    # Lifted on this connection only, to plant the row the CHECK refuses.
    await db.execute(text("PRAGMA ignore_check_constraints = ON"))
    db.add(Feedback(profile_id=profile_id, recommendation_id=recs[1].id, sentiment="mixed"))
    await db.flush()

    assert await svc.artist_sentiments(profile_id) == {"artist a": 1}
    assert await svc.feedback_tracks_since(profile_id, None) == (["Artist A — Good Song"], [])
    assert await svc.feedback_count_since(profile_id, None) == 1


async def test_feedback_count_since_windows_on_the_cutoff_and_the_session(db, profile_id, other_profile_id):
    """Only verdicts recorded after the cutoff, and never another session's."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(
        db, profile_id, [_track("Old Song", "Old Artist"), _track("New Song", "New Artist")]
    )
    old = await svc.record_feedback(profile_id, recs[0].id, "positive")
    old.created_at = _old(months=3)
    await svc.record_feedback(profile_id, recs[1].id, "negative")
    _, other_recs = await delivered_reply(
        db, other_profile_id, [_track("Other Song", "Other Artist")]
    )
    await svc.record_feedback(other_profile_id, other_recs[0].id, "positive")
    await db.flush()

    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    assert await svc.feedback_count_since(profile_id, None) == 2
    assert await svc.feedback_count_since(profile_id, cutoff) == 1
    assert await svc.feedback_count_since(999999, None) == 0


async def test_feedback_tracks_since_splits_the_verdicts_newest_first(db, profile_id, other_profile_id):
    """Each side is its own newest-first capped list, with genres inline."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(
        db,
        profile_id,
        [
            _track("First Like", "Liked Artist", genres=["Jazz", "Bebop"]),
            _track("Second Like", "Liked Artist"),
            _track("A Dislike", "Hated Artist", genres=["pagode"]),
        ],
    )
    for rec, sentiment in zip(recs, ("positive", "positive", "negative")):
        await svc.record_feedback(profile_id, rec.id, sentiment)
    _, other_recs = await delivered_reply(
        db, other_profile_id, [_track("Other Like", "Other Artist")]
    )
    await svc.record_feedback(other_profile_id, other_recs[0].id, "positive")

    liked, disliked = await svc.feedback_tracks_since(profile_id, None)

    assert liked == [
        "Liked Artist — Second Like",
        "Liked Artist — First Like [jazz, bebop]",
    ]
    assert disliked == ["Hated Artist — A Dislike [pagode]"]
    assert await svc.feedback_tracks_since(profile_id, None, limit=1) == (
        ["Liked Artist — Second Like"],
        ["Hated Artist — A Dislike [pagode]"],
    )


async def test_feedback_tracks_since_drops_verdicts_before_the_cutoff(db, profile_id):
    """Only what was rated after the last rewrite feeds the next one."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(
        db, profile_id, [_track("Old Song", "Old Artist"), _track("New Song", "New Artist")]
    )
    old = await svc.record_feedback(profile_id, recs[0].id, "positive")
    old.created_at = _old(months=3)
    await svc.record_feedback(profile_id, recs[1].id, "positive")
    await db.flush()

    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    liked, disliked = await svc.feedback_tracks_since(profile_id, cutoff)

    assert liked == ["New Artist — New Song"]
    assert disliked == []


async def test_resubmitted_feedback_updates_a_single_row(db, profile_id):
    """Re-rating the same recommendation overwrites the stored verdict instead
    of stacking a second row behind the unique constraint."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(
        db, profile_id, [_track("Twice Song", "Twice Artist")]
    )
    rec = recs[0]

    await svc.record_feedback(profile_id, rec.id, "positive", comment="first")
    await svc.record_feedback(profile_id, rec.id, "negative", comment="second")

    result = await db.execute(
        select(Feedback).where(
            Feedback.recommendation_id == rec.id,
            Feedback.profile_id == profile_id,
        )
    )
    rows = result.scalars().all()
    assert len(rows) == 1
    assert (rows[0].sentiment, rows[0].comment) == ("negative", "second")


async def test_resending_the_same_verdict_keeps_its_timestamp(db, profile_id):
    """An identical resend must not move a consumed verdict into the next
    profile rewrite window."""
    svc = MemoryService(db)
    _, recs = await delivered_reply(db, profile_id, [_track("Same Song", "Same Artist")])
    first = await svc.record_feedback(profile_id, recs[0].id, "positive")
    first.created_at = _old(months=3)
    await db.flush()
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)

    await svc.record_feedback(profile_id, recs[0].id, "positive")

    assert await svc.feedback_count_since(profile_id, cutoff) == 0
