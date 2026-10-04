"""The conversation routes over ASGI: which chat a new one reuses, what the
history list holds, and what a transcript carries.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.models.conversation import Conversation, Message
from app.models.feedback import Feedback
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.models.recommendation import Recommendation
from app.services import conversation_service, profile_display
from tests._profile_helpers import NO_MOVES, ensure_user


@pytest.fixture
async def caller_profile_id(db, client, auth_headers) -> int:
    """A profile for the logged-in fixture user: the owner the routes resolve."""
    user_id = (await client.get("/api/auth/me", headers=auth_headers)).json()["user_id"]
    profile = UserProfile(user_id=user_id, profile_text="likes rock", display_text="rock")
    db.add(profile)
    await db.flush()
    return profile.id


async def _conversation(db, profile_id: int, **fields) -> Conversation:
    conversation = Conversation(profile_id=profile_id, **fields)
    db.add(conversation)
    await db.flush()
    return conversation


async def _message(db, conversation_id: int, role: str, content: str, **fields) -> Message:
    message = Message(
        conversation_id=conversation_id, role=role, content=content, **fields
    )
    db.add(message)
    await db.flush()
    return message


async def test_a_created_chat_starts_untitled(client, auth_headers, caller_profile_id):
    response = await client.post("/api/conversations", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["title"] is None
    assert set(body) == {"id", "title", "updated_at"}


async def test_a_second_create_reuses_the_empty_draft(
    db, client, auth_headers, caller_profile_id
):
    first = (await client.post("/api/conversations", headers=auth_headers)).json()

    second = (await client.post("/api/conversations", headers=auth_headers)).json()

    assert second["id"] == first["id"]
    assert datetime.fromisoformat(second["updated_at"]) > datetime.fromisoformat(
        first["updated_at"]
    )

    await _message(db, second["id"], "user", "something upbeat")
    third = (await client.post("/api/conversations", headers=auth_headers)).json()

    assert third["id"] != second["id"]


async def test_the_list_is_last_active_first(
    db, client, auth_headers, caller_profile_id
):
    now = datetime.now(timezone.utc)
    stale = await _conversation(db, caller_profile_id, updated_at=now - timedelta(days=2))
    recent = await _conversation(db, caller_profile_id, updated_at=now)
    middle = await _conversation(db, caller_profile_id, updated_at=now - timedelta(hours=1))
    ordered = [recent.id, middle.id, stale.id]
    # SQLite hands a read-back timestamp over naive.
    db.expire_all()

    response = await client.get("/api/conversations", headers=auth_headers)

    rows = response.json()
    assert [row["id"] for row in rows] == ordered
    assert all(datetime.fromisoformat(row["updated_at"]).tzinfo is not None for row in rows)

    kept = await conversation_service.list_conversations(db, caller_profile_id, limit=2)
    assert [row.id for row in kept] == ordered[:2]


async def test_the_transcript_carries_each_messages_tracks_and_proposal(
    db, client, auth_headers, caller_profile_id
):
    conversation = await _conversation(db, caller_profile_id)
    asked = await _message(db, conversation.id, "user", "something upbeat")
    proposal = ProfileProposal(
        profile_id=caller_profile_id,
        kind="chat",
        status="pending",
        values=json.dumps({"display_text": "rock\nsynth pop"}),
        expected_version=1,
        summary="adds synth pop",
        diff=json.dumps({"added": ["synth pop"], "removed": []}),
        conversation_id=conversation.id,
    )
    db.add(proposal)
    await db.flush()
    answered = await _message(
        db, conversation.id, "assistant", "try these", proposal_id=proposal.id
    )
    rated = Recommendation(
        profile_id=caller_profile_id,
        message_id=answered.id,
        source="deezer",
        source_id="d1",
        title="Bright Song",
        artist="Rec Artist",
        title_key="bright song",
        artist_key="rec artist",
        external_url="https://example.com/t",
        explanation="upbeat synth pop",
        genres=json.dumps(["synth pop"]),
    )
    db.add_all(
        [
            rated,
            Recommendation(
                profile_id=caller_profile_id,
                message_id=answered.id,
                source="deezer",
                source_id="d2",
                title="Quiet Song",
                artist="Rec Artist",
                title_key="quiet song",
                artist_key="rec artist",
                external_url="https://example.com/u",
                explanation="calmer synth pop",
                genres=json.dumps(["synth pop"]),
            ),
        ]
    )
    await db.flush()
    db.add(
        Feedback(
            profile_id=caller_profile_id, recommendation_id=rated.id, sentiment="positive"
        )
    )
    await db.flush()

    response = await client.get(
        f"/api/conversations/{conversation.id}", headers=auth_headers
    )

    body = response.json()
    assert body["title"] is None
    assert [message["id"] for message in body["messages"]] == [asked.id, answered.id]
    assert body["messages"][0]["recommendations"] == []
    assert body["messages"][0]["proposal"] is None
    track, unrated = body["messages"][1]["recommendations"]
    assert track["id"] == "deezer:d1"
    assert track["reason"] == "upbeat synth pop"
    assert track["genres"] == ["synth pop"]
    assert track["verdict"] == "positive"
    assert unrated["verdict"] is None
    assert body["messages"][1]["proposal"] == {
        "id": proposal.id,
        "summary": "adds synth pop",
        "status": "pending",
        "added": ["synth pop"],
        "removed": [],
        "features": NO_MOVES,
        "proposed": {
            "display_text": "rock\nsynth pop",
            "genres": [], "artists_core": [], "instruments": [], "avoid": [],
        },
    }


async def test_a_translated_transcript_translates_every_proposal_in_one_call(
    db, client, auth_headers, caller_profile_id, monkeypatch
):
    calls: list[list[str]] = []

    async def translate_lines(lines, target):
        calls.append(lines)
        return [f"{line} em português" for line in lines]

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    profile = await db.get(UserProfile, caller_profile_id)
    profile.language = "pt-BR"
    profile.display_text_pt = "rock"
    conversation = await _conversation(db, caller_profile_id)
    for line in ("synth pop", "jazz"):
        proposal = ProfileProposal(
            profile_id=caller_profile_id,
            kind="chat",
            status="accepted",
            values="{}",
            expected_version=1,
            summary=f"adds {line}",
            diff=json.dumps({"added": [line], "removed": []}),
            conversation_id=conversation.id,
        )
        db.add(proposal)
        await db.flush()
        await _message(
            db, conversation.id, "assistant", "try these", proposal_id=proposal.id
        )

    response = await client.get(
        f"/api/conversations/{conversation.id}", headers=auth_headers
    )

    assert [message["proposal"]["added"] for message in response.json()["messages"]] == [
        ["synth pop em português"],
        ["jazz em português"],
    ]
    assert len(calls) == 1


async def test_another_profiles_chat_is_not_found(
    db, client, auth_headers, caller_profile_id
):
    await ensure_user(db, "other-user")
    other = UserProfile(user_id="other-user", profile_text="", display_text="")
    db.add(other)
    await db.flush()
    theirs = await _conversation(db, other.id)

    response = await client.get(f"/api/conversations/{theirs.id}", headers=auth_headers)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "no_conversation"
