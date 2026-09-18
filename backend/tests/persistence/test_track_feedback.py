"""Track verdicts: which recommendation the user's wording resolves to, and what
recording one writes.
"""
import logging

from app.services.memory_service import MemoryService, RecentRecommendation
from app.services.planner import TrackFeedback
from app.services.track_feedback import apply_track_feedback, match_recent, recent_labels

def _recent(
    artist: str, title: str, rec_id: int = 1, message_id: int | None = None
) -> RecentRecommendation:
    return RecentRecommendation(id=rec_id, artist=artist, title=title, message_id=message_id)


def _track(title: str, artist: str, source_id: str) -> dict:
    return {
        "title": title,
        "artist": artist,
        "source": "deezer",
        "source_id": source_id,
        "external_url": "https://example.com/t",
    }


def test_recent_labels_number_each_reply_from_one_oldest_reply_first():
    """What the planner block shows: replies in the order they were sent, each
    track numbered as the user saw it."""
    recent = [
        _recent("Grouper", "Heavy Water", message_id=2),
        _recent("Ride", "Vapour Trail", message_id=2),
        _recent("Duster", "Constellations", message_id=1),
        _recent("Slowdive", "Alison", message_id=1),
    ]

    assert recent_labels(recent) == [
        "1. Slowdive — Alison",
        "2. Duster — Constellations",
        "1. Ride — Vapour Trail",
        "2. Grouper — Heavy Water",
    ]


def test_recent_labels_keep_rows_without_a_reply_in_one_group():
    """Rows never attached to a message number as a single run, wherever they sit."""
    recent = [
        _recent("Second Loose", "Second Song"),
        _recent("In A Reply", "Reply Song", message_id=1),
        _recent("First Loose", "First Song"),
    ]

    assert recent_labels(recent) == [
        "1. First Loose — First Song",
        "2. Second Loose — Second Song",
        "1. In A Reply — Reply Song",
    ]


def test_a_verdict_copied_off_a_label_matches_its_recommendation():
    """The planner copies artist and title out of the line, without the number."""
    recent = [_recent("Slowdive", "Alison", message_id=1)]
    artist, title = recent_labels(recent)[0].split(". ", 1)[1].split(" — ")

    assert match_recent([TrackFeedback(artist, title, "positive")], recent) == [
        (recent[0], "positive")
    ]


def test_a_verdict_matches_through_case_diacritics_and_a_version_qualifier():
    """The user names the track their own way; the stored spelling is the
    catalog's."""
    recent = [_recent("Café Tacvba", "Eres (Remastered 2011)")]

    assert match_recent([TrackFeedback("CAFE TACVBA", "eres", "positive")], recent) == [
        (recent[0], "positive")
    ]


def test_a_verdict_naming_nothing_recommended_is_dropped():
    """Only tracks this session was actually handed can be rated."""
    recent = [_recent("Rec Artist", "Rec Song")]

    assert match_recent([TrackFeedback("Other Artist", "Other Song", "negative")], recent) == []


def test_a_repeated_track_is_rated_where_it_stands_now():
    """`recent` is newest-first, so the newest listing of a repeated pick wins."""
    newest = _recent("Rec Artist", "Rec Song", rec_id=2)
    older = _recent("Rec Artist", "Rec Song", rec_id=1)

    assert match_recent([TrackFeedback("Rec Artist", "Rec Song", "positive")], [newest, older]) == [
        (newest, "positive")
    ]


def test_verdicts_that_match_nothing_are_logged(caplog):
    """A verdict the caller cannot place leaves a trace instead of vanishing."""
    with caplog.at_level(logging.INFO, logger="app.services.track_feedback"):
        assert match_recent([TrackFeedback("Ghost", "Song", "positive")], [_recent("A", "B")]) == []

    assert "matched none" in caplog.text


async def test_a_verdict_on_a_track_never_recommended_records_nothing(db):
    feedback = await apply_track_feedback(
        db,
        999999,
        source="deezer",
        source_id="never-recommended",
        sentiment="positive",
    )

    assert feedback is None


async def test_a_verdict_lands_on_the_recommendation_it_names(db, profile_id):
    _, recs = await MemoryService(db).save_assistant_message(
        profile_id, "reply", [_track("Loved Song", "Rec Artist", "d1")]
    )

    feedback = await apply_track_feedback(
        db,
        profile_id,
        source="deezer",
        source_id="d1",
        sentiment="positive",
        comment="on repeat",
    )

    assert (feedback.recommendation_id, feedback.sentiment) == (recs[0].id, "positive")


async def test_resubmitting_a_verdict_flips_the_stored_one(db, profile_id):
    await MemoryService(db).save_assistant_message(
        profile_id, "reply", [_track("Soured Song", "Rec Artist", "d2")]
    )

    liked = await apply_track_feedback(
        db, profile_id, source="deezer", source_id="d2", sentiment="positive"
    )
    disliked = await apply_track_feedback(
        db, profile_id, source="deezer", source_id="d2", sentiment="negative"
    )

    assert disliked.id == liked.id
    assert disliked.sentiment == "negative"
