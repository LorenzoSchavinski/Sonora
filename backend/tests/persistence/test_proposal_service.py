"""ProposalService's one-pending invariant: a newer proposal supersedes the older;
the stored diff always carries every list.
"""
import json

import pytest
from sqlalchemy import func, select

from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.services import profile_display
from app.services.profile_diff import FeatureMoves, ProfileDiff
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import (
    ProposalService,
    pending_fields,
    proposal_fields,
    stored_diff,
)
from tests._profile_helpers import ensure_user

SESSION = "proposal-service"


@pytest.fixture(autouse=True)
async def _user(db):
    await ensure_user(db, SESSION)


def _update(display_text: str) -> ProfileUpdate:
    return ProfileUpdate(
        expected_version=1,
        values=(("profile_text", f"likes {display_text}"), ("display_text", display_text)),
    )


async def test_a_proposal_stores_its_diff_whole_and_serves_it_as_fields(db, profile_id):
    """Every list is present with both directions, so the client reads one shape
    whether or not a list moved."""
    update = ProfileUpdate(
        expected_version=1,
        values=(("display_text", "jazz"),),
        diff=ProfileDiff(added=("jazz",), avoid=FeatureMoves(remove=("pagode",))),
    )

    proposal = await ProposalService(db).propose(profile_id, update, kind="chat", summary="+ jazz")

    expected_diff = {
        "added": ["jazz"],
        "removed": [],
        "features": {
            "genres": {"add": [], "remove": []},
            "artists_core": {"add": [], "remove": []},
            "instruments": {"add": [], "remove": []},
            "avoid": {"add": [], "remove": ["pagode"]},
        },
    }
    assert json.loads(proposal.diff) == expected_diff
    profile = await db.get(UserProfile, profile_id)
    assert proposal_fields(proposal, profile, stored_diff(proposal)) == {
        "id": proposal.id,
        "summary": "+ jazz",
        **expected_diff,
        "proposed": {
            "display_text": "jazz",
            "genres": [], "artists_core": [], "instruments": [], "avoid": [],
        },
    }


async def _translated_profile(db) -> UserProfile:
    """A pt-BR profile holding its summary in both languages, line for line."""
    profile = UserProfile(
        user_id=SESSION,
        profile_text="likes rock",
        display_text="rock\nno pagode",
        display_text_pt="rock em português\nsem pagode",
        language="pt-BR",
    )
    db.add(profile)
    await db.flush()
    return profile


async def test_a_translated_profile_reads_its_pending_proposal_in_portuguese(db, monkeypatch):
    """Removed lines map onto their stored translation by position, added lines
    are translated for the card; the stored diff and the feature moves stay English."""
    calls: list[tuple[list[str], str]] = []

    async def translate_lines(lines, target):
        calls.append((lines, target))
        return [f"{line} em português" for line in lines]

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    profile = await _translated_profile(db)
    update = ProfileUpdate(
        expected_version=1,
        values=(("display_text", "no pagode\njazz"),),
        diff=ProfileDiff(added=("jazz",), removed=("rock",), genres=FeatureMoves(add=("jazz",))),
    )
    proposal = await ProposalService(db).propose(profile.id, update, kind="chat", summary="+ jazz")

    fields = await pending_fields(proposal, profile)

    assert (fields["added"], fields["removed"]) == (["jazz em português"], ["rock em português"])
    assert fields["features"]["genres"] == {"add": ["jazz"], "remove": []}
    assert calls == [(["jazz"], "pt-BR")]
    assert json.loads(proposal.diff)["added"] == ["jazz"]


async def test_a_pending_proposal_carries_its_accepted_values_in_the_shown_language(
    db, monkeypatch
):
    """The client edits from these: kept lines read as the profile's translation,
    added lines as the card's, the lists as the proposal stores them."""

    async def translate_lines(lines, target):
        return [f"{line} em português" for line in lines]

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    profile = await _translated_profile(db)
    update = ProfileUpdate(
        expected_version=1,
        values=(
            ("display_text", "no pagode\njazz"),
            ("taste_features", '{"genres": ["jazz"], "avoid": ["pagode"]}'),
        ),
        diff=ProfileDiff(added=("jazz",), removed=("rock",), genres=FeatureMoves(add=("jazz",))),
    )
    proposal = await ProposalService(db).propose(profile.id, update, kind="chat", summary="+ jazz")

    fields = await pending_fields(proposal, profile)

    assert fields["proposed"] == {
        "display_text": "sem pagode\njazz em português",
        "genres": ["jazz"],
        "artists_core": [],
        "instruments": [],
        "avoid": ["pagode"],
    }


async def test_a_failed_card_translation_shows_the_english_lines(db, monkeypatch):
    async def translate_lines(lines, target):
        return None

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    profile = await _translated_profile(db)
    update = ProfileUpdate(
        expected_version=1,
        values=(("display_text", "rock\nno pagode\njazz"),),
        diff=ProfileDiff(added=("jazz",)),
    )
    proposal = await ProposalService(db).propose(profile.id, update, kind="chat", summary="+ jazz")

    fields = await pending_fields(proposal, profile)

    assert (fields["added"], fields["removed"]) == (["jazz"], [])


async def test_an_english_profile_reads_its_proposal_as_stored(db, monkeypatch):
    async def translate_lines(lines, target):
        raise AssertionError("an English profile never translates")

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    profile = UserProfile(user_id=SESSION, profile_text="likes rock", display_text="rock")
    db.add(profile)
    await db.flush()
    update = ProfileUpdate(
        expected_version=1,
        values=(("display_text", "jazz"),),
        diff=ProfileDiff(added=("jazz",), removed=("rock",)),
    )
    proposal = await ProposalService(db).propose(profile.id, update, kind="chat", summary="+ jazz")

    fields = await pending_fields(proposal, profile)

    assert (fields["added"], fields["removed"]) == (["jazz"], ["rock"])


async def test_a_newer_proposal_supersedes_the_pending_one(db, profile_id):
    service = ProposalService(db)

    first = await service.propose(profile_id, _update("jazz"), kind="chat", summary="jazz")
    assert await service.pending(profile_id) is first

    second = await service.propose(profile_id, _update("blues"), kind="chat", summary="blues")
    await db.refresh(first)

    assert await service.pending(profile_id) is second
    assert first.status == "superseded"
    assert first.resolved_at is not None
    assert second.status == "pending"
    pending_count = await db.scalar(
        select(func.count()).select_from(ProfileProposal).where(
            ProfileProposal.profile_id == profile_id,
            ProfileProposal.status == "pending",
        )
    )
    assert pending_count == 1


async def test_pending_is_scoped_to_the_session(db, profile_id, make_profile):
    service = ProposalService(db)
    await service.propose(profile_id, _update("jazz"), kind="chat", summary="jazz")

    other_profile_id = await make_profile("other-session")
    assert await service.pending(other_profile_id) is None
