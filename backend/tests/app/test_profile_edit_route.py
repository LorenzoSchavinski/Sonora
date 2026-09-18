"""The edit route's explicit taste lists: they land over whatever the text edit
implied, and the request is refused whole on an unknown term, a missing or stale
version, or a pending proposal.
"""
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.api import profile as profile_api
from app.models.profile_proposal import ProfileProposal
from app.services import profile_service
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService
from tests._profile_helpers import ScriptedLLM, moves, rock_profile

SESSION = "edit-lists"
FEATURES = {
    "genres": ["rock"],
    "instruments": ["guitar"],
    "artists_core": ["Nirvana"],
    "avoid": ["pagode"],
}


async def _seed(db) -> int:
    profile = await rock_profile(db, SESSION, taste_features=json.dumps(FEATURES))
    db.add(profile)
    await db.commit()
    return profile.id


async def _edit(db, profile_id: int, **body) -> dict:
    return await profile_api.edit_profile(
        profile_api.EditProfileRequest(**body), profile_id=profile_id, db=db
    )


async def _recorded(session_factory) -> list[ProfileProposal]:
    async with session_factory() as session:
        return list(await session.scalars(select(ProfileProposal)))


async def _stored_features(db) -> dict:
    return json.loads((await profile_service.get_profile(db, SESSION)).taste_features)


async def test_a_list_only_edit_lands_without_a_profile_call_and_records_one_edit(
    db, session_factory, monkeypatch
):
    """The lists are the user's own choice: no LLM, an omitted list holds, and the
    edit is recorded once with the moves it made."""
    llm = ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    profile_id = await _seed(db)

    result = await _edit(db, profile_id, genres=[" Rock", "Jazz", "jazz", ""], expected_version=1)

    assert result["edit_status"] == "updated"
    assert result["profile_version"] == 2
    assert result["taste_features"] == {**FEATURES, "genres": ["rock", "jazz"]}
    assert result["display_text"] == "rock"
    assert llm.calls == 0
    recorded = await _recorded(session_factory)
    assert len(recorded) == 1
    assert (recorded[0].kind, recorded[0].status) == ("edit", "accepted")
    assert recorded[0].summary == "+ genres: Jazz"
    assert json.loads(recorded[0].diff) == {
        "added": [], "removed": [], "features": moves(genres={"add": ["Jazz"]}),
    }


async def test_explicit_lists_override_what_the_text_edit_implied(
    db, session_factory, monkeypatch
):
    """Text first, lists last: the LLM's genre moves lose to the genres the user
    typed, one diff describes the final state, and one edit is recorded."""
    llm = ScriptedLLM([{
        "added": [], "removed": [],
        "features": moves(genres={"add": ["jazz"], "remove": ["rock"]}, avoid={"add": ["ambient"]}),
    }])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    profile_id = await _seed(db)

    result = await _edit(db, profile_id, display_text="now jazz only", genres=["blues"], expected_version=1)

    assert result["edit_status"] == "provider"
    assert result["display_text"] == "now jazz only"
    assert result["taste_features"] == {
        **FEATURES, "genres": ["blues"], "avoid": ["pagode", "ambient"],
    }
    assert llm.calls == 1
    recorded = await _recorded(session_factory)
    assert len(recorded) == 1
    assert json.loads(recorded[0].diff) == {
        "added": ["now jazz only"],
        "removed": ["rock"],
        "features": moves(
            genres={"add": ["blues"], "remove": ["rock"]}, avoid={"add": ["ambient"]}
        ),
    }
    assert recorded[0].expected_version == 1


async def test_unknown_terms_are_refused_before_any_write(db, session_factory):
    profile_id = await _seed(db)

    with pytest.raises(HTTPException) as raised:
        await _edit(
            db,
            profile_id,
            genres=["rock", "not-a-genre"],
            instruments=["guitar", "kazoo-x"],
            avoid=[],
            expected_version=1,
        )

    assert raised.value.status_code == 422
    assert raised.value.detail == {
        "code": "unknown_terms",
        "message": "Some genres or instruments are not in the vocabulary.",
        "terms": ["not-a-genre", "kazoo-x"],
    }
    assert await _stored_features(db) == FEATURES
    assert await _recorded(session_factory) == []


async def test_a_list_without_its_version_is_refused(db):
    profile_id = await _seed(db)

    with pytest.raises(HTTPException) as raised:
        await _edit(db, profile_id, genres=["jazz"])

    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "expected_version_required"
    assert await _stored_features(db) == FEATURES


async def test_a_stale_version_conflicts(db, session_factory, monkeypatch):
    """The lists were edited against a profile that has moved on: refused whole,
    before any profile call."""
    llm = ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    profile_id = await _seed(db)

    with pytest.raises(HTTPException) as raised:
        await _edit(db, profile_id, display_text="now jazz only", genres=["jazz"], expected_version=7)

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "code": "version_conflict",
        "message": "Profile was updated elsewhere.",
    }
    assert llm.calls == 0
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.display_text, profile.profile_version) == ("rock", 1)
    assert await _recorded(session_factory) == []


async def test_a_pending_proposal_blocks_before_the_422_checks(db):
    """A pending proposal wins even against a payload that would also fail
    both the version and the vocabulary checks: 409, never a 422."""
    profile_id = await _seed(db)
    pending = await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary="jazz instead of rock",
    )
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await _edit(db, profile_id, genres=["not-a-genre"])

    assert raised.value.status_code == 409
    assert raised.value.detail["pending_proposal"]["id"] == pending.id
    assert await _stored_features(db) == FEATURES
    assert await db.scalar(select(func.count()).select_from(ProfileProposal)) == 1
