"""The generation routes as the mobile client drives them: the job id, the poll
that carries the profile, its ownership, and the pending-proposal refusal."""
from app.models.conversation import Conversation
from app.models.profile import UserProfile
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService
from tests._profile_helpers import commit_user

_DESCRIPTION = {"description": "I like jazz"}


async def test_a_queued_generation_is_polled_to_its_profile(client, auth_headers, jobs):
    queued = await client.post(
        "/api/profile/generate-from-text", json=_DESCRIPTION, headers=auth_headers
    )

    assert queued.status_code == 202
    job_id = queued.json()["job_id"]

    await jobs.run_inline(job_id)
    body = (await client.get(f"/api/profile/jobs/{job_id}", headers=auth_headers)).json()

    assert (body["status"], body["source"], body["stage"], body["error"]) == (
        "succeeded",
        "text",
        "saving",
        None,
    )
    assert body["profile"]["profile_text"] == "likes jazz"


async def test_another_users_job_is_not_found(client, auth_headers, jobs, session_factory):
    other = await commit_user(session_factory, "other-user")
    job_id = await jobs.submit(
        other, "text", {"description": "I like jazz", "language": "en"}
    )
    await jobs.run_inline(job_id)

    response = await client.get(f"/api/profile/jobs/{job_id}", headers=auth_headers)

    assert response.status_code == 404


async def test_a_pending_proposal_still_refuses_a_new_generation(
    db, client, auth_headers, jobs
):
    user_id = (await client.get("/api/auth/me", headers=auth_headers)).json()["user_id"]
    profile = UserProfile(
        user_id=user_id, profile_text="likes rock", display_text="rock"
    )
    db.add(profile)
    await db.flush()
    conversation = Conversation(profile_id=profile.id)
    db.add(conversation)
    await db.flush()
    pending = await ProposalService(db).propose(
        profile.id,
        ProfileUpdate(expected_version=1, values=(("display_text", "jazz"),)),
        kind="chat",
        summary="+ jazz",
        conversation_id=conversation.id,
    )
    # Committed, so the job service's own sessions never wait on this one's lock.
    await db.commit()

    response = await client.post(
        "/api/profile/generate-from-text", json=_DESCRIPTION, headers=auth_headers
    )

    assert response.status_code == 409
    assert response.json()["detail"]["pending_proposal"]["id"] == pending.id
