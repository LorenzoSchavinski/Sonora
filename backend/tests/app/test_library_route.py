"""The library route: only the caller's rows, the verdict filters, search over
the displayed fields, and the id cursor."""
from app.api import library as library_api
from app.services.memory_service import MemoryService
from tests._profile_helpers import delivered_reply


def _track(title: str, artist: str = "Rec Artist") -> dict:
    return {
        "title": title,
        "artist": artist,
        "source": "deezer",
        "external_url": "https://example.com/t",
    }


async def _list(
    db,
    profile_id: int,
    *,
    filter: str = "all",
    q: str = "",
    cursor: int | None = None,
    limit: int = 30,
) -> dict:
    return await library_api.list_library(
        filter=filter, q=q, cursor=cursor, limit=limit, profile_id=profile_id, db=db
    )


def _ids(body: dict) -> list[int]:
    return [item["recommendation_id"] for item in body["items"]]


async def test_another_profiles_rows_are_not_listed(db, profile_id, make_profile):
    other_profile_id = await make_profile("other-session")
    _, mine = await delivered_reply(db, profile_id, [_track("Mine")])
    await delivered_reply(db, other_profile_id, [_track("Theirs")])

    assert _ids(await _list(db, profile_id)) == [mine[0].id]


async def test_each_filter_keeps_its_verdicts(db, profile_id):
    _, (unrated, liked, disliked) = await delivered_reply(
        db, profile_id, [_track("Unrated"), _track("Liked"), _track("Disliked")]
    )
    memory = MemoryService(db)
    await memory.record_feedback(profile_id, liked.id, "positive")
    await memory.record_feedback(profile_id, disliked.id, "negative")

    assert _ids(await _list(db, profile_id)) == [liked.id, unrated.id]
    assert _ids(await _list(db, profile_id, filter="liked")) == [liked.id]
    assert _ids(await _list(db, profile_id, filter="disliked")) == [disliked.id]


async def test_search_matches_a_suffix_the_title_key_strips(db, profile_id):
    _, (live, _studio) = await delivered_reply(
        db, profile_id, [_track("Song (Live)"), _track("Song")]
    )

    assert _ids(await _list(db, profile_id, q="LIVE song")) == [live.id]


async def test_the_search_cursor_is_the_last_returned_match(db, profile_id):
    _, (older, _skipped, newer) = await delivered_reply(
        db, profile_id, [_track("Blue One"), _track("Red"), _track("Blue Two")]
    )

    first = await _list(db, profile_id, q="blue", limit=1)
    second = await _list(db, profile_id, q="blue", cursor=first["next_cursor"], limit=1)

    assert (_ids(first), first["next_cursor"]) == ([newer.id], newer.id)
    assert (_ids(second), second["next_cursor"]) == ([older.id], None)
