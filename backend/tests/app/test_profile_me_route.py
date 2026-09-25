"""What /profile/me reports beyond the profile itself: the proposal a client
resuming mid-question still owes an answer, and the chat to answer it in.
"""
from app.api import profile as profile_api
from app.models.conversation import Conversation
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService
from tests._profile_helpers import NO_MOVES, rock_profile

SESSION = "me-session"


async def _seed(db) -> int:
    profile = await rock_profile(db, SESSION)
    db.add(profile)
    await db.flush()
    return profile.id


async def test_me_carries_the_open_proposal_and_the_chat_it_was_asked_in(db):
    profile_id = await _seed(db)

    body = await profile_api.get_me(profile_id=profile_id, db=db)
    assert body["pending_proposal"] is None
    assert body["display_text"] == "rock"

    conversation = Conversation(profile_id=profile_id)
    db.add(conversation)
    await db.flush()
    pending = await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(
            expected_version=1,
            values=(("display_text", "jazz"),),
        ),
        kind="chat",
        summary="+ jazz",
        conversation_id=conversation.id,
    )

    body = await profile_api.get_me(profile_id=profile_id, db=db)
    assert body["pending_proposal"] == {
        "id": pending.id,
        "summary": "+ jazz",
        "added": [],
        "removed": [],
        "features": NO_MOVES,
        "proposed": {
            "display_text": "jazz",
            "genres": [], "artists_core": [], "instruments": [], "avoid": [],
        },
        "status": "pending",
        "conversation_id": conversation.id,
    }

    pending.status = "accepted"
    await db.flush()

    body = await profile_api.get_me(profile_id=profile_id, db=db)
    assert body["pending_proposal"] is None
