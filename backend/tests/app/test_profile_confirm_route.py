"""The confirm route: accept applies through the profile CAS, reject changes
nothing, edits merge over the proposal, anything else is a 404.
"""
import json
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from app.api import profile_confirm
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.services import profile_service
from app.services.memory_service import MemoryService
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService

SESSION = "confirm-session"


class _RewriteLLM:
    """Profile-role stand-in serving the rewrite the trigger asks for."""

    async def generate_json(self, messages, temperature, max_tokens=None) -> dict:
        return {"profile_text": "reconciled taste", "display_text": "jazz and blues"}


async def _seed(db) -> ProfileProposal:
    """A version-1 profile plus one pending chat proposal against it."""
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features='{"genres": ["rock"], "instruments": ["guitar"]}',
        )
    )
    await db.flush()
    proposal = await ProposalService(db).propose(
        SESSION,
        ProfileUpdate(
            expected_version=1,
            values=(
                ("profile_text", "now likes jazz"),
                ("display_text", "jazz"),
                ("taste_features", '{"genres": ["jazz"], "instruments": ["piano"]}'),
            ),
        ),
        kind="chat",
        summary="jazz instead of rock",
    )
    await db.commit()
    return proposal


async def _bank_window(db, accepted: int, verdicts: int) -> None:
    """Changes already accepted and tracks already rated in the rewrite window."""
    for i in range(accepted):
        db.add(
            ProfileProposal(
                session_id=SESSION,
                kind="chat",
                status="accepted",
                values="{}",
                expected_version=1,
                summary=f"change {i}",
                resolved_at=datetime.now(timezone.utc),
            )
        )
    memory = MemoryService(db)
    _, recs = await memory.save_assistant_message(
        SESSION,
        "reply",
        [
            {
                "title": f"Song {i}",
                "artist": "Rated Artist",
                "source": "deezer",
                "external_url": "https://example.com/t",
            }
            for i in range(verdicts)
        ],
    )
    for rec in recs:
        await memory.record_feedback(SESSION, rec.id, "positive")
    await db.flush()


async def _confirm(
    db,
    proposal_id: int,
    accept: bool,
    edited: dict | None = None,
    session_id: str = SESSION,
) -> dict:
    return await profile_confirm.confirm_proposal(
        profile_confirm.ConfirmProposalRequest(
            proposal_id=proposal_id, accept=accept, edited=edited
        ),
        session_id=session_id,
        db=db,
    )


async def _stored(session_factory, model, session_id: str = SESSION):
    async with session_factory() as session:
        return await session.scalar(select(model).where(model.session_id == session_id))


async def test_accept_applies_the_values_and_bumps_the_version(db, session_factory):
    proposal = await _seed(db)

    body = await _confirm(db, proposal.id, accept=True)

    assert body == {
        "proposal_id": proposal.id,
        "status": "accepted",
        "profile_version": 2,
        "display_text": "jazz",
        "profile_rewritten": False,
    }
    stored = await _stored(session_factory, UserProfile)
    assert stored.profile_text == "now likes jazz"
    assert json.loads(stored.taste_features) == {"genres": ["jazz"], "instruments": ["piano"]}
    resolved = await _stored(session_factory, ProfileProposal)
    assert resolved.status == "accepted"
    assert resolved.resolved_at is not None


async def test_reject_leaves_the_profile_untouched(db, session_factory):
    proposal = await _seed(db)

    body = await _confirm(db, proposal.id, accept=False)

    assert body == {
        "proposal_id": proposal.id,
        "status": "rejected",
        "profile_rewritten": False,
    }
    stored = await _stored(session_factory, UserProfile)
    assert (stored.profile_text, stored.display_text, stored.profile_version) == (
        "likes rock", "rock", 1
    )
    assert (await _stored(session_factory, ProfileProposal)).status == "rejected"


async def test_accepting_the_fifth_change_rewrites_the_profile(db, monkeypatch):
    """With four changes and ten verdicts banked, this accept fills the window."""
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: _RewriteLLM())
    proposal = await _seed(db)
    await _bank_window(db, accepted=4, verdicts=10)

    body = await _confirm(db, proposal.id, accept=True)

    assert body["profile_rewritten"] is True
    assert body["display_text"] == "jazz and blues"
    # The accept bumped the version to 2, the rewrite that followed it to 3.
    assert body["profile_version"] == 3


async def test_rejecting_never_rewrites_even_on_a_full_window(db, monkeypatch):
    """A rejection changes nothing, so there is nothing new to reconcile."""
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: _RewriteLLM())
    proposal = await _seed(db)
    await _bank_window(db, accepted=5, verdicts=10)

    body = await _confirm(db, proposal.id, accept=False)

    assert body["profile_rewritten"] is False


async def test_edits_merge_over_the_proposal_and_canonicalize(db, session_factory):
    proposal = await _seed(db)

    body = await _confirm(
        db,
        proposal.id,
        accept=True,
        edited={"display_text": "  jazz and blues ", "genres": ["Jazz", " Blues ", ""]},
    )

    assert body["display_text"] == "jazz and blues"
    stored = await _stored(session_factory, UserProfile)
    # Only the edited list is replaced.
    assert json.loads(stored.taste_features) == {
        "genres": ["jazz", "blues"],
        "instruments": ["piano"],
    }
    assert stored.profile_text == "now likes jazz"


async def test_edits_merge_onto_the_profile_when_the_proposal_kept_its_features(
    db, session_factory
):
    """A proposal that touched no taste_features merges onto the profile's lists."""
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features=json.dumps(
                {
                    "recommendation_brief": "loud guitars, no ambient",
                    "genres": ["rock"],
                    "instruments": ["guitar"],
                    "artists_core": ["Nirvana"],
                    "avoid": ["ambient"],
                }
            ),
        )
    )
    await db.flush()
    proposal = await ProposalService(db).propose(
        SESSION,
        ProfileUpdate(
            expected_version=1,
            values=(("profile_text", "now likes jazz"), ("display_text", "jazz")),
        ),
        kind="chat",
        summary="jazz instead of rock",
    )
    await db.commit()

    await _confirm(db, proposal.id, accept=True, edited={"genres": ["Jazz"]})

    stored = await _stored(session_factory, UserProfile)
    assert json.loads(stored.taste_features) == {
        "recommendation_brief": "loud guitars, no ambient",
        "genres": ["jazz"],
        "instruments": ["guitar"],
        "artists_core": ["Nirvana"],
        "avoid": ["ambient"],
    }


def test_edits_outside_the_editable_fields_are_rejected_by_validation():
    """Handler-direct stand-in for the 422 FastAPI answers to this body."""
    with pytest.raises(ValidationError):
        profile_confirm.ConfirmProposalRequest(
            proposal_id=1, accept=True, edited={"profile_text": "mine now"}
        )
    with pytest.raises(ValidationError):
        profile_confirm.ConfirmProposalRequest(proposal_id=1, accept=True, edited={})


async def test_another_sessions_proposal_is_not_found(db):
    proposal = await _seed(db)

    with pytest.raises(HTTPException) as raised:
        await _confirm(db, proposal.id, accept=True, session_id="someone-else")

    assert raised.value.status_code == 404


async def test_a_profile_changed_since_the_proposal_conflicts(db):
    proposal = await _seed(db)
    profile = await db.scalar(select(UserProfile).where(UserProfile.session_id == SESSION))
    profile.profile_version = 2
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await _confirm(db, proposal.id, accept=True)

    assert raised.value.status_code == 409


async def test_a_resolved_proposal_cannot_be_confirmed_again(db):
    proposal = await _seed(db)
    await _confirm(db, proposal.id, accept=True)

    with pytest.raises(HTTPException) as raised:
        await _confirm(db, proposal.id, accept=False)

    assert raised.value.status_code == 404
