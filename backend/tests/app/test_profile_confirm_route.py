"""The confirm route: accept applies through the profile CAS, reject changes
nothing, edits merge over the proposal, anything else is a 404.
"""
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import profile_confirm
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.services import profile_display, profile_service
from app.services.profile_diff import FeatureMoves, ProfileDiff
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService, proposal_fields, stored_diff
from tests._profile_helpers import NO_MOVES, ScriptedLLM, bank_window, ensure_user, rock_profile

SESSION = "confirm-session"


@pytest.fixture(autouse=True)
async def _user(db):
    await ensure_user(db, SESSION)


async def _seed(db) -> tuple[int, ProfileProposal]:
    """A version-1 profile plus one pending chat proposal against it."""
    profile = await rock_profile(
        db, SESSION, taste_features='{"genres": ["rock"], "instruments": ["guitar"]}'
    )
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    proposal = await ProposalService(db).propose(
        profile_id,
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
    return profile_id, proposal


async def _confirm(
    db,
    profile_id: int,
    proposal_id: int,
    accept: bool,
    edited: dict | None = None,
) -> dict:
    return await profile_confirm.confirm_proposal(
        profile_confirm.ConfirmProposalRequest(
            proposal_id=proposal_id, accept=accept, edited=edited
        ),
        profile_id=profile_id,
        db=db,
    )


async def _stored_profile(session_factory, user_id: str = SESSION):
    async with session_factory() as session:
        return await session.scalar(select(UserProfile).where(UserProfile.user_id == user_id))


async def _stored_proposal(session_factory, profile_id: int):
    async with session_factory() as session:
        return await session.scalar(
            select(ProfileProposal).where(ProfileProposal.profile_id == profile_id)
        )


async def test_accept_applies_the_values_and_bumps_the_version(db, session_factory):
    profile_id, proposal = await _seed(db)

    body = await _confirm(db, profile_id, proposal.id, accept=True)

    assert body == {
        "proposal_id": proposal.id,
        "status": "accepted",
        "profile_version": 2,
        "display_text": "jazz",
        "profile_rewritten": False,
    }
    stored = await _stored_profile(session_factory)
    assert stored.profile_text == "now likes jazz"
    assert json.loads(stored.taste_features) == {"genres": ["jazz"], "instruments": ["piano"]}
    resolved = await _stored_proposal(session_factory, profile_id)
    assert resolved.status == "accepted"
    assert resolved.resolved_at is not None


async def test_reject_leaves_the_profile_untouched(db, session_factory):
    profile_id, proposal = await _seed(db)

    body = await _confirm(db, profile_id, proposal.id, accept=False)

    assert body == {
        "proposal_id": proposal.id,
        "status": "rejected",
        "profile_rewritten": False,
    }
    stored = await _stored_profile(session_factory)
    assert (stored.profile_text, stored.display_text, stored.profile_version) == (
        "likes rock", "rock", 1
    )
    assert (await _stored_proposal(session_factory, profile_id)).status == "rejected"


async def test_accepting_the_fifth_change_rewrites_the_profile(db, monkeypatch):
    """Four changes and ten verdicts are banked; this accept's own addition is the
    5th accepted change, tripping the 30-verdicts-or-5-accepted-changes window."""
    rewrite = ScriptedLLM([{"profile_text": "reconciled taste", "display_text": "jazz and blues"}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: rewrite)
    profile_id, proposal = await _seed(db)
    await bank_window(db, profile_id, accepted=4, verdicts=10)

    body = await _confirm(db, profile_id, proposal.id, accept=True)

    assert body["profile_rewritten"] is True
    assert body["display_text"] == "jazz and blues"
    # The accept bumped the version to 2, the rewrite that followed it to 3.
    assert body["profile_version"] == 3


async def test_edits_merge_over_the_proposal_and_canonicalize(db, session_factory):
    profile_id, proposal = await _seed(db)

    body = await _confirm(
        db,
        profile_id,
        proposal.id,
        accept=True,
        edited={"display_text": "  jazz and blues ", "genres": ["Jazz", " Blues ", ""]},
    )

    assert body["display_text"] == "jazz and blues"
    stored = await _stored_profile(session_factory)
    # Only the edited list is replaced.
    assert json.loads(stored.taste_features) == {
        "genres": ["jazz", "blues"],
        "instruments": ["piano"],
    }
    assert stored.profile_text == "now likes jazz"


async def test_an_edited_accept_records_the_lines_the_user_kept(db, session_factory):
    """The proposal's diff is the LLM's; once the user edits the text, the log
    must claim only what actually changed against the profile."""
    profile = await rock_profile(db, SESSION, display_text="rock\nno pagode")
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    proposal = await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(
            expected_version=1,
            values=(("display_text", "no pagode\njazz\nblues"),),
            diff=ProfileDiff(added=("jazz", "blues"), removed=("rock",)),
        ),
        kind="chat",
        summary="+ jazz\n+ blues\n- rock",
    )
    await db.commit()

    body = await _confirm(
        db, profile_id, proposal.id, accept=True, edited={"display_text": "rock \nno pagode\n jazz "}
    )

    assert body["display_text"] == "rock\nno pagode\njazz"
    resolved = await _stored_proposal(session_factory, profile_id)
    assert json.loads(resolved.diff) == {
        "added": ["jazz"],
        "removed": [],
        "features": NO_MOVES,
    }


async def test_an_edited_accept_in_portuguese_stores_english_as_the_canonical(
    db, session_factory, monkeypatch
):
    """A pt-BR user edits the card in Portuguese: kept lines map back to their
    English, the typed line is translated, and display_text stays English."""
    calls: list[tuple[list[str], str]] = []

    async def translate_lines(lines, target):
        calls.append((lines, target))
        if target == "en":
            return [line.removesuffix(" em português") for line in lines]
        return [f"{line} em português" for line in lines]

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    profile = await rock_profile(
        db,
        SESSION,
        display_text="rock\nno pagode",
        display_text_pt="rock em português\nsem pagode",
        language="pt-BR",
    )
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    proposal = await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(
            expected_version=1,
            values=(("display_text", "rock\nno pagode\njazz"),),
            diff=ProfileDiff(added=("jazz",)),
        ),
        kind="chat",
        summary="+ jazz",
    )
    await db.commit()

    body = await _confirm(
        db,
        profile_id,
        proposal.id,
        accept=True,
        edited={"display_text": "rock em português\nsem pagode\ncurte jazz em português"},
    )

    assert body["display_text"] == "rock em português\nsem pagode\ncurte jazz em português"
    assert calls == [(["jazz"], "pt-BR"), (["curte jazz em português"], "en")]
    stored = await _stored_profile(session_factory)
    assert stored.display_text == "rock\nno pagode\ncurte jazz"
    assert stored.display_text_pt == "rock em português\nsem pagode\ncurte jazz em português"
    resolved = await _stored_proposal(session_factory, profile_id)
    assert json.loads(resolved.diff) == {
        "added": ["curte jazz"],
        "removed": [],
        "features": NO_MOVES,
    }


async def test_a_portuguese_accept_editing_only_a_list_keeps_the_proposals_english_lines(
    db, session_factory, monkeypatch
):
    """The client resends the card's text alongside a list edit; the proposal's
    untouched lines map back to its English, never through a back translation."""
    calls: list[tuple[list[str], str]] = []

    async def translate_lines(lines, target):
        calls.append((lines, target))
        return [f"{line} em português" for line in lines]

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    profile = await rock_profile(
        db,
        SESSION,
        display_text="rock\nno pagode",
        display_text_pt="rock em português\nsem pagode",
        language="pt-BR",
        taste_features='{"genres": ["rock"]}',
    )
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    proposal = await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(
            expected_version=1,
            values=(
                ("display_text", "rock\nno pagode\njazz"),
                ("taste_features", '{"genres": ["rock", "jazz"]}'),
            ),
            diff=ProfileDiff(added=("jazz",), genres=FeatureMoves(add=("jazz",))),
        ),
        kind="chat",
        summary="+ jazz",
    )
    await db.commit()

    await _confirm(
        db,
        profile_id,
        proposal.id,
        accept=True,
        edited={
            "display_text": "rock em português\nsem pagode\njazz em português",
            "genres": ["rock", "blues"],
        },
    )

    assert [target for _, target in calls] == ["pt-BR"]
    stored = await _stored_profile(session_factory)
    assert stored.display_text == "rock\nno pagode\njazz"
    assert stored.display_text_pt == "rock em português\nsem pagode\njazz em português"
    assert json.loads(stored.taste_features) == {"genres": ["rock", "blues"]}


async def test_accepting_a_rejection_lands_in_the_avoid_list(db, session_factory):
    """The hard gate reads the stored avoid list, so the accept must write it;
    profile_text is the rewrite's to change, not the proposal's."""
    profile = await rock_profile(db, SESSION, taste_features='{"avoid": ["ambient"]}')
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    proposal = await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(
            expected_version=1,
            values=(
                ("display_text", "rock\nno pagode"),
                ("taste_features", '{"avoid": ["ambient", "pagode"]}'),
            ),
            diff=ProfileDiff(added=("no pagode",), avoid=FeatureMoves(add=("pagode",))),
        ),
        kind="chat",
        summary="+ no pagode\n+ avoid: pagode",
    )
    await db.commit()
    assert proposal_fields(proposal, profile, stored_diff(proposal))["features"]["avoid"] == {
        "add": ["pagode"], "remove": [],
    }

    await _confirm(db, profile_id, proposal.id, accept=True)

    stored = await _stored_profile(session_factory)
    assert stored.display_text == "rock\nno pagode"
    assert json.loads(stored.taste_features) == {"avoid": ["ambient", "pagode"]}
    assert stored.profile_text == "likes rock"


async def test_an_edited_avoid_list_drops_the_proposals_addition(db, session_factory):
    """The user's rewrite of the avoid list is final; the proposal's own addition
    does not get silently re-added just because the edit omitted it."""
    profile = await rock_profile(db, SESSION, taste_features='{"avoid": ["ambient"]}')
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    proposal = await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(
            expected_version=1,
            values=(("taste_features", '{"avoid": ["ambient", "pagode"]}'),),
            diff=ProfileDiff(avoid=FeatureMoves(add=("pagode",))),
        ),
        kind="chat",
        summary="+ avoid: pagode",
    )
    await db.commit()

    await _confirm(db, profile_id, proposal.id, accept=True, edited={"avoid": ["ambient"]})

    stored = await _stored_profile(session_factory)
    assert json.loads(stored.taste_features) == {"avoid": ["ambient"]}


async def test_an_edited_accept_with_an_unknown_term_is_refused_whole(db, session_factory):
    """The vocabulary check is the edit route's; the proposal stays pending and
    the profile untouched."""
    profile_id, proposal = await _seed(db)

    with pytest.raises(HTTPException) as raised:
        await _confirm(
            db, profile_id, proposal.id, accept=True,
            edited={"genres": ["jazz", "not-a-genre"], "instruments": ["kazoo-x"]},
        )

    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "unknown_terms"
    assert raised.value.detail["terms"] == ["not-a-genre", "kazoo-x"]
    stored = await _stored_profile(session_factory)
    assert (stored.profile_text, stored.profile_version) == ("likes rock", 1)
    assert (await _stored_proposal(session_factory, profile_id)).status == "pending"


async def test_another_sessions_proposal_is_not_found(db):
    profile_id, proposal = await _seed(db)

    with pytest.raises(HTTPException) as raised:
        await _confirm(db, 999999, proposal.id, accept=True)

    assert raised.value.status_code == 404


async def test_a_profile_changed_since_the_proposal_conflicts(db):
    profile_id, proposal = await _seed(db)
    profile = await db.scalar(select(UserProfile).where(UserProfile.user_id == SESSION))
    profile.profile_version = 2
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await _confirm(db, profile_id, proposal.id, accept=True)

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "code": "version_conflict",
        "message": "Profile was updated elsewhere.",
    }
