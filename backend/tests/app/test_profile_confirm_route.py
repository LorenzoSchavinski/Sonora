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
from app.services import profile_display, profile_service
from app.services.memory_service import MemoryService
from app.services.profile_diff import TASTE_LISTS, FeatureMoves, ProfileDiff
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService, proposal_fields, stored_diff

SESSION = "confirm-session"
NO_MOVES = {name: {"add": [], "remove": []} for name in TASTE_LISTS}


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


async def test_accept_refills_the_translation_of_a_portuguese_profile(
    db, session_factory, monkeypatch
):
    """The accepted lines are English; the pt-BR profile shows their translation."""
    calls: list[tuple[list[str], str]] = []

    async def translate_lines(lines, target):
        calls.append((lines, target))
        return [f"{line} em português" for line in lines]

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            display_text_pt="rock em português",
            language="pt-BR",
        )
    )
    await db.flush()
    proposal = await ProposalService(db).propose(
        SESSION,
        ProfileUpdate(
            expected_version=1,
            values=(("display_text", "jazz"),),
            diff=ProfileDiff(added=("jazz",), removed=("rock",)),
        ),
        kind="chat",
        summary="+ jazz\n- rock",
    )
    await db.commit()

    body = await _confirm(db, proposal.id, accept=True)

    assert body["display_text"] == "jazz em português"
    assert calls == [(["jazz"], "pt-BR")]
    stored = await _stored(session_factory, UserProfile)
    assert (stored.display_text, stored.display_text_pt) == ("jazz", "jazz em português")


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
    """Four changes and ten verdicts are banked; this accept's own addition is the
    5th accepted change, tripping the 30-verdicts-or-5-accepted-changes window."""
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


async def test_an_edited_accept_records_the_lines_the_user_kept(db, session_factory):
    """The proposal's diff is the LLM's; once the user edits the text, the log
    must claim only what actually changed against the profile."""
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock\nno pagode"))
    await db.flush()
    proposal = await ProposalService(db).propose(
        SESSION,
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
        db, proposal.id, accept=True, edited={"display_text": "rock \nno pagode\n jazz "}
    )

    assert body["display_text"] == "rock\nno pagode\njazz"
    resolved = await _stored(session_factory, ProfileProposal)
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
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock\nno pagode",
            display_text_pt="rock em português\nsem pagode",
            language="pt-BR",
        )
    )
    await db.flush()
    proposal = await ProposalService(db).propose(
        SESSION,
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
        proposal.id,
        accept=True,
        edited={"display_text": "rock em português\nsem pagode\ncurte jazz em português"},
    )

    assert body["display_text"] == "rock em português\nsem pagode\ncurte jazz em português"
    assert calls == [(["curte jazz em português"], "en")]
    stored = await _stored(session_factory, UserProfile)
    assert stored.display_text == "rock\nno pagode\ncurte jazz"
    assert stored.display_text_pt == "rock em português\nsem pagode\ncurte jazz em português"
    resolved = await _stored(session_factory, ProfileProposal)
    assert json.loads(resolved.diff) == {
        "added": ["curte jazz"],
        "removed": [],
        "features": NO_MOVES,
    }


async def _seed_rejection(db) -> ProfileProposal:
    """A profile avoiding ambient, plus a pending proposal rejecting pagode."""
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features='{"avoid": ["ambient"]}',
        )
    )
    await db.flush()
    proposal = await ProposalService(db).propose(
        SESSION,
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
    return proposal


async def test_accepting_a_rejection_lands_in_the_avoid_list(db, session_factory):
    """The hard gate reads the stored avoid list, so the accept must write it;
    profile_text is the rewrite's to change, not the proposal's."""
    proposal = await _seed_rejection(db)
    assert proposal_fields(proposal, stored_diff(proposal))["features"]["avoid"] == {
        "add": ["pagode"], "remove": [],
    }

    await _confirm(db, proposal.id, accept=True)

    stored = await _stored(session_factory, UserProfile)
    assert stored.display_text == "rock\nno pagode"
    assert json.loads(stored.taste_features) == {"avoid": ["ambient", "pagode"]}
    assert stored.profile_text == "likes rock"


async def test_accepting_a_lift_moves_the_genre_out_of_avoid_and_into_genres(
    db, session_factory
):
    """The values a lift proposes land as computed: the term leaves avoid and
    joins genres, the other lists and profile_text hold."""
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock, hates pagode",
            display_text="rock",
            taste_features='{"genres": ["rock"], "artists_core": ["Nirvana"], "avoid": ["pagode"]}',
        )
    )
    await db.flush()
    proposal = await ProposalService(db).propose(
        SESSION,
        ProfileUpdate(
            expected_version=1,
            values=(
                ("display_text", "rock\ncurte pagode"),
                (
                    "taste_features",
                    '{"genres": ["rock", "pagode"], "artists_core": ["Nirvana"], "avoid": []}',
                ),
            ),
            diff=ProfileDiff(
                added=("curte pagode",),
                genres=FeatureMoves(add=("pagode",)),
                avoid=FeatureMoves(remove=("pagode",)),
            ),
        ),
        kind="chat",
        summary="+ curte pagode\n+ genres: pagode\n- avoid: pagode",
    )
    await db.commit()

    await _confirm(db, proposal.id, accept=True)

    stored = await _stored(session_factory, UserProfile)
    assert stored.display_text == "rock\ncurte pagode"
    assert json.loads(stored.taste_features) == {
        "genres": ["rock", "pagode"],
        "artists_core": ["Nirvana"],
        "avoid": [],
    }
    assert stored.profile_text == "likes rock, hates pagode"


async def test_an_edited_avoid_list_keeps_the_rejection_and_recomputes_the_diff(
    db, session_factory
):
    """A user rewriting the avoid list on accept does not undo the rejection they
    just stated, and the log claims only what the profile did not already hold."""
    proposal = await _seed_rejection(db)

    await _confirm(db, proposal.id, accept=True, edited={"avoid": ["sertanejo"]})

    stored = await _stored(session_factory, UserProfile)
    assert json.loads(stored.taste_features) == {"avoid": ["sertanejo", "pagode"]}
    resolved = await _stored(session_factory, ProfileProposal)
    assert json.loads(resolved.diff) == {
        "added": ["no pagode"],
        "removed": [],
        "features": {
            **NO_MOVES,
            "avoid": {"add": ["sertanejo", "pagode"], "remove": ["ambient"]},
        },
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
    assert raised.value.detail == {
        "code": "version_conflict",
        "message": "Profile was updated elsewhere.",
    }


async def test_a_resolved_proposal_cannot_be_confirmed_again(db):
    proposal = await _seed(db)
    await _confirm(db, proposal.id, accept=True)

    with pytest.raises(HTTPException) as raised:
        await _confirm(db, proposal.id, accept=False)

    assert raised.value.status_code == 404
