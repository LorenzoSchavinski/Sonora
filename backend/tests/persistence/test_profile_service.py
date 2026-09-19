"""Profile-service write paths: save, edit, the artist-list guard on LLM-written
summary lines, the addition an applied edit records, the version conflict between
concurrent editors, the pending-proposal block, and NO_PERSIST.
"""
import json
import logging

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import pytest

from app.api import profile as profile_api
from app.models.conversation import Conversation
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.services import profile_display, profile_service
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService
from app.services.request_telemetry import NO_PERSIST, RequestRecord, requested
from tests._profile_helpers import (
    NO_MOVES,
    ScriptedLLM,
    bank_window,
    ensure_user,
    moves,
    rock_profile,
)

SESSION = "profile-service"


@pytest.fixture(autouse=True)
async def _user(db):
    await ensure_user(db, SESSION)
_CORE_ARTISTS = ["Bring Me The Horizon", "Deftones"]

# An edit's answer: the lines are the user's, so only the list moves count.
_EDIT_ANSWER = {"added": [], "removed": [], "features": moves(genres={"add": ["jazz"]})}
_EDIT_CHANGE_HEADING = "The user edited their summary by hand (+ added line, - removed line):"

_PENDING_SUMMARY = "jazz instead of rock"


async def _proposal_count(db) -> int:
    return await db.scalar(select(func.count()).select_from(ProfileProposal))


async def _hold_proposal(db, profile_id: int) -> ProfileProposal:
    """A chat proposal left pending in the chat that asked, prepared against
    profile_version 1."""
    conversation = Conversation(profile_id=profile_id)
    db.add(conversation)
    await db.flush()
    return await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary=_PENDING_SUMMARY,
        conversation_id=conversation.id,
    )


def _stated_change(llm: ScriptedLLM) -> str:
    """The <stated_change> block of the first prompt the stand-in was handed."""
    user = llm.prompts[0][1].content
    return user.split("<stated_change>\n", 1)[1].split("\n</stated_change>", 1)[0]


_PT_SUFFIX = " em português"


def _install_translator(monkeypatch, *, failing: bool = False) -> list[tuple[list[str], str]]:
    """A translate_lines stand-in that suffixes lines into Portuguese and strips
    the suffix back into English, recording its calls; failing answers None."""
    calls: list[tuple[list[str], str]] = []

    async def translate_lines(lines, target):
        calls.append((list(lines), target))
        if failing:
            return None
        if target == "pt-BR":
            return [line + _PT_SUFFIX for line in lines]
        return [line.removesuffix(_PT_SUFFIX) for line in lines]

    monkeypatch.setattr(profile_display, "translate_lines", translate_lines)
    return calls


async def _portuguese_profile(db) -> UserProfile:
    return await rock_profile(
        db,
        SESSION,
        display_text="rock\nno pagode",
        display_text_pt="rock em português\nsem pagode",
        language="pt-BR",
    )


async def test_partial_profile_update_preserves_existing_fields(db):
    """save_profile merges into the row: only the given fields change, the
    rest (and the version bump) hold."""
    db.add(
        await rock_profile(
            db,
            SESSION,
            taste_features='{"genres": ["rock"]}',
            preferred_catalog="spotify",
            profile_version=4,
        )
    )
    await db.flush()

    profile = await profile_service.save_profile(
        db,
        SESSION,
        {"profile_text": "now likes jazz", "display_text": ""},
        language="en",
    )

    assert profile.profile_text == "now likes jazz"
    assert profile.display_text == "rock"
    assert profile.taste_features == '{"genres": ["rock"]}'
    assert profile.preferred_catalog == "spotify"
    assert profile.profile_version == 5


async def test_a_generated_profile_drops_an_artist_list_display_line(db, monkeypatch, caplog):
    """The prompt forbids an artist-list line; the write path enforces it."""
    llm = ScriptedLLM([{
        "profile_text": "likes heavy modern rock",
        "display_text": (
            "Reference points: Bring Me The Horizon and Deftones.\n"
            "modern heavy rock with clean-to-scream vocals"
        ),
        "taste_features": {"artists_core": _CORE_ARTISTS},
    }])
    monkeypatch.setattr(profile_api, "get_llm_for_role", lambda _role: llm)

    with caplog.at_level(logging.INFO, logger="app.services.profile_display"):
        result = await profile_api.generate_from_text(
            profile_api.TextProfileRequest(description="I like heavy rock"),
            user_id=SESSION,
            db=db,
        )

    assert result["display_text"] == "modern heavy rock with clean-to-scream vocals"
    assert "Dropped artist-list display line" in caplog.text


async def test_generating_a_portuguese_profile_stores_english_and_shows_its_translation(
    db, monkeypatch
):
    """The LLM writes English whatever the language; a pt-BR profile stores the
    translation beside it and the response shows that."""
    llm = ScriptedLLM([{"profile_text": "now likes jazz", "display_text": "jazz"}])
    monkeypatch.setattr(profile_api, "get_llm_for_role", lambda _role: llm)
    calls = _install_translator(monkeypatch)

    result = await profile_api.generate_from_text(
        profile_api.TextProfileRequest(description="curto rock", language="pt-BR"),
        user_id=SESSION,
        db=db,
    )

    assert result["language"] == "pt-BR"
    assert result["display_text"] == "jazz em português"
    assert "Brazilian Portuguese" not in llm.prompts[0][0].content
    assert calls == [(["jazz"], "pt-BR")]
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.language, profile.display_text, profile.display_text_pt) == (
        "pt-BR", "jazz", "jazz em português"
    )


async def test_a_language_only_edit_is_a_plain_column_write(db, monkeypatch):
    """Switching the language says nothing about taste: no profile call, no
    addition, and the response carries the new value. A switch to pt-BR
    fills the missing translation."""
    llm = ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    calls = _install_translator(monkeypatch)
    db.add(await rock_profile(db, SESSION))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(language="pt-BR"),
        profile_id=profile_id,
        db=db,
    )

    assert result["edit_status"] == "updated"
    assert result["language"] == "pt-BR"
    assert result["profile_version"] == 2
    assert result["display_text"] == "rock em português"
    assert calls == [(["rock"], "pt-BR")]
    assert llm.calls == 0
    assert await _proposal_count(db) == 0
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.language, profile.display_text_pt) == ("pt-BR", "rock em português")


async def test_a_portuguese_edit_keeps_its_lines_and_mirrors_them_into_english(
    db, monkeypatch
):
    """The user edits the translation: it is stored as written, unchanged lines
    map back to their English by position, new ones are translated, and the
    list moves are asked over the English summary."""
    llm = ScriptedLLM([_EDIT_ANSWER])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    calls = _install_translator(monkeypatch)
    db.add(await _portuguese_profile(db))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="sem pagode\njazz em português"),
        profile_id=profile_id,
        db=db,
    )

    assert result["edit_status"] == "provider"
    assert result["display_text"] == "sem pagode\njazz em português"
    assert calls == [(["jazz em português"], "en")]
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.display_text, profile.display_text_pt) == (
        "no pagode\njazz", "sem pagode\njazz em português"
    )
    assert "rock\nno pagode" in llm.prompts[0][1].content
    assert _stated_change(llm) == f"{_EDIT_CHANGE_HEADING}\n+ jazz\n- rock"


async def test_a_portuguese_edit_lands_its_new_lines_untranslated_when_deepl_fails(
    db, monkeypatch, caplog
):
    llm = ScriptedLLM([_EDIT_ANSWER])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    _install_translator(monkeypatch, failing=True)
    db.add(await _portuguese_profile(db))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    with caplog.at_level(logging.WARNING, logger="app.services.profile_display"):
        result = await profile_api.edit_profile(
            profile_api.EditProfileRequest(display_text="sem pagode\njazz em português"),
            profile_id=profile_id,
            db=db,
        )

    assert result["display_text"] == "sem pagode\njazz em português"
    assert "untranslated" in caplog.text
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.display_text, profile.display_text_pt) == (
        "no pagode\njazz em português", "sem pagode\njazz em português"
    )


async def test_profile_edit_keeps_the_lines_verbatim_and_applies_the_list_moves(
    db, session_factory, monkeypatch
):
    """The user's lines land as written; the LLM answers only the list moves the
    edit implies, and its own lines are ignored. profile_text waits for the
    rewrite. The edit is recorded as an accepted addition carrying the diff."""
    llm = ScriptedLLM([{
        "added": ["not the user's line"],
        "removed": ["no pagode"],
        "features": moves(genres={"add": ["Jazz"], "remove": ["rock"]}),
    }])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(
        await rock_profile(
            db,
            SESSION,
            display_text="rock\nno pagode",
            taste_features='{"genres": ["rock"], "avoid": ["pagode"]}',
        )
    )
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="no pagode\njazz"),
        profile_id=profile_id,
        db=db,
    )

    assert result["edit_status"] == "provider"
    assert result["degraded"] is False
    assert result["profile_version"] == 2
    assert result["display_text"] == "no pagode\njazz"
    assert result["profile_text"] == "likes rock"
    assert result["taste_features"] == {"genres": ["jazz"], "avoid": ["pagode"]}
    # One edit is one addition, and the window it feeds is nowhere near full.
    assert result["profile_rewritten"] is False
    # The call reads the shown summary, the four lists and the rendered line
    # edit, never profile_text.
    prompt = "\n".join(message.content for message in llm.prompts[0])
    assert "rock\nno pagode" in prompt and '"genres": ["rock"]' in prompt
    assert _stated_change(llm) == f"{_EDIT_CHANGE_HEADING}\n+ jazz\n- rock"
    assert "likes rock" not in prompt
    async with session_factory() as session:
        recorded = (await session.scalars(select(ProfileProposal))).all()
    assert len(recorded) == 1
    assert (recorded[0].kind, recorded[0].status) == ("edit", "accepted")
    assert recorded[0].expected_version == 1
    assert recorded[0].resolved_at is not None
    assert recorded[0].summary == "+ jazz\n- rock\n+ genres: jazz\n- genres: rock"
    assert json.loads(recorded[0].diff) == {
        "added": ["jazz"],
        "removed": ["rock"],
        "features": moves(genres={"add": ["jazz"], "remove": ["rock"]}),
    }
    assert json.loads(recorded[0].values)["display_text"] == "no pagode\njazz"


async def test_a_hand_edit_keeps_the_artist_list_line_the_user_typed(db, monkeypatch):
    """The guard is on LLM-written lines only: the user's own words land verbatim."""
    llm = ScriptedLLM([_EDIT_ANSWER])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(await rock_profile(db, SESSION, taste_features=json.dumps({"artists_core": _CORE_ARTISTS})))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))
    typed = "Reference points: Bring Me The Horizon and Deftones."

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text=typed),
        profile_id=profile_id,
        db=db,
    )

    assert result["display_text"] == typed


async def test_an_unchanged_edit_records_no_addition(db, monkeypatch):
    """Saving the shown summary untouched costs no addition and no profile call."""
    llm = ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(await rock_profile(db, SESSION))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="rock"),
        profile_id=profile_id,
        db=db,
    )

    assert result["edit_status"] == "unchanged"
    assert result["profile_version"] == 1
    assert llm.calls == 0
    assert await _proposal_count(db) == 0


async def test_a_catalog_only_edit_records_no_addition(db):
    """Switching the playback catalog says nothing about taste."""
    db.add(
        UserProfile(
            user_id=SESSION, profile_text="likes rock", preferred_catalog="spotify"
        )
    )
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(preferred_catalog="deezer"),
        profile_id=profile_id,
        db=db,
    )

    assert result["edit_status"] == "updated"
    assert result["preferred_catalog"] == "deezer"
    assert result["profile_rewritten"] is False
    assert await _proposal_count(db) == 0


async def test_a_disabled_catalog_is_refused_before_any_write(db, monkeypatch):
    """A catalog outside CATALOG_PROVIDERS is never searched, so preferring it
    would relink nothing; the edit is refused whole."""
    monkeypatch.setattr(profile_api, "enabled_providers", lambda: ["deezer", "itunes"])
    db.add(
        UserProfile(
            user_id=SESSION, profile_text="likes rock", preferred_catalog="deezer"
        )
    )
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    with pytest.raises(HTTPException) as raised:
        await profile_api.edit_profile(
            profile_api.EditProfileRequest(preferred_catalog="spotify"),
            profile_id=profile_id,
            db=db,
        )

    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "catalog_disabled"
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.preferred_catalog, profile.profile_version) == ("deezer", 1)


async def test_a_pending_proposal_blocks_a_display_text_edit(db, monkeypatch):
    """The edit's version bump would strand the proposal, so it is refused whole:
    no profile write, no profile call, no addition."""
    llm = ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(await rock_profile(db, SESSION))
    await db.flush()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))
    pending = await _hold_proposal(db, profile_id)
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await profile_api.edit_profile(
            profile_api.EditProfileRequest(display_text="now jazz only"),
            profile_id=profile_id,
            db=db,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "pending_proposal": {
            "id": pending.id,
            "summary": _PENDING_SUMMARY,
            "added": [],
            "removed": [],
            "features": NO_MOVES,
            "conversation_id": pending.conversation_id,
        }
    }
    assert llm.calls == 0
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.display_text, profile.profile_version) == ("rock", 1)
    assert await _proposal_count(db) == 1


async def test_a_pending_proposal_blocks_regenerating_the_profile_from_text(db, monkeypatch):
    """A regenerated profile would strand the proposal exactly as an edit would,
    so the request is refused before it spends a profile call."""
    llm = ScriptedLLM([])
    monkeypatch.setattr(profile_api, "get_llm_for_role", lambda _role: llm)
    db.add(await rock_profile(db, SESSION))
    await db.flush()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))
    pending = await _hold_proposal(db, profile_id)
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await profile_api.generate_from_text(
            profile_api.TextProfileRequest(description="I like jazz"),
            user_id=SESSION,
            db=db,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "pending_proposal": {
            "id": pending.id,
            "summary": _PENDING_SUMMARY,
            "added": [],
            "removed": [],
            "features": NO_MOVES,
            "conversation_id": pending.conversation_id,
        }
    }
    assert llm.calls == 0
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.profile_text, profile.profile_version) == ("likes rock", 1)


@pytest.mark.parametrize("accept", [False, True])
async def test_an_edit_goes_through_once_the_proposal_is_resolved(db, monkeypatch, accept):
    """Rejecting or accepting lifts the block; an accept also bumps the version
    the edit then builds on."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: ScriptedLLM([_EDIT_ANSWER])
    )
    db.add(await rock_profile(db, SESSION))
    await db.flush()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))
    pending = await _hold_proposal(db, profile_id)
    await db.commit()
    await ProposalService(db).confirm(profile_id, pending.id, accept, None, None)
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="now jazz only"),
        profile_id=profile_id,
        db=db,
    )

    assert result["edit_status"] == "provider"
    assert result["display_text"] == "now jazz only"
    assert result["profile_version"] == (3 if accept else 2)


async def test_an_edit_that_fills_the_window_rewrites_the_profile(db, monkeypatch):
    """Four changes and ten verdicts are banked; this edit's own addition is the
    5th accepted change, tripping the 30-verdicts-or-5-accepted-changes window."""
    llm = ScriptedLLM(
        [_EDIT_ANSWER, {"profile_text": "reconciled taste", "display_text": "jazz and blues"}]
    )
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(await rock_profile(db, SESSION))
    await db.flush()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))
    await bank_window(db, profile_id, accepted=4, verdicts=10)
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="now jazz only"),
        profile_id=profile_id,
        db=db,
    )

    assert result["profile_rewritten"] is True
    assert result["display_text"] == "jazz and blues"
    # The edit bumped the version to 2, the rewrite that followed it to 3.
    assert result["profile_version"] == 3
    # The edit's own lines and moves are part of what the rewrite reconciled.
    rewrite_prompt = "\n".join(message.content for message in llm.prompts[1])
    assert "+ now jazz only\n- rock\nnow likes genre: jazz" in rewrite_prompt


async def test_profile_edit_lands_its_lines_when_no_provider_answers(
    db, session_factory, monkeypatch, caplog
):
    """The lines are the user's own, so they land without the LLM; only the
    list moves are lost, and the recorded diff says so."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: ScriptedLLM([RuntimeError("down")])
    )
    monkeypatch.setattr(profile_service, "get_fallback_llm_for_role", lambda _role: None)
    db.add(await rock_profile(db, SESSION, taste_features='{"genres": ["rock"]}'))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    with caplog.at_level(logging.WARNING, logger="app.services.profile_service"):
        result = await profile_api.edit_profile(
            profile_api.EditProfileRequest(display_text="now jazz only"),
            profile_id=profile_id,
            db=db,
        )

    assert result["edit_status"] == "raw_fallback"
    assert result["degraded"] is True
    assert result["display_text"] == "now jazz only"
    assert result["profile_text"] == "likes rock"
    assert result["taste_features"] == {"genres": ["rock"]}
    assert "lands its lines with no list moves" in caplog.text
    async with session_factory() as session:
        recorded = (await session.scalars(select(ProfileProposal))).all()
    assert len(recorded) == 1
    assert (recorded[0].kind, recorded[0].status) == ("edit", "accepted")
    assert recorded[0].summary == "+ now jazz only\n- rock"
    assert json.loads(recorded[0].diff) == {
        "added": ["now jazz only"], "removed": ["rock"], "features": NO_MOVES,
    }


async def test_a_chat_proposal_with_no_usable_line_is_a_noop_not_a_failure(db, monkeypatch):
    """Nothing added and a removal naming no shown line leave nothing to confirm,
    but the provider did answer, so the call is served rather than failed."""
    monkeypatch.setattr(
        profile_service,
        "get_llm_for_role",
        lambda _role: ScriptedLLM([{"added": [], "removed": ["not shown"]}]),
    )
    db.add(await rock_profile(db, SESSION))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))
    record = RequestRecord()

    update = await profile_service.update_from_feedback(db, profile_id, "oi", record)

    assert update.is_noop
    assert update.expected_version == 1
    assert record.llm["profile"].served_model is not None


async def test_a_chat_proposal_falls_back_when_the_primary_answers_a_non_object(
    db, monkeypatch
):
    """Valid JSON that isn't an object (a bare list) counts as a failed attempt,
    so the fallback provider still gets a turn."""
    primary = ScriptedLLM([[]])
    fallback = ScriptedLLM([{"added": ["jazz"], "removed": []}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: primary)
    monkeypatch.setattr(profile_service, "get_fallback_llm_for_role", lambda _role: fallback)
    db.add(await rock_profile(db, SESSION))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    update = await profile_service.update_from_feedback(db, profile_id, "agora curto jazz")

    assert update.diff.added == ("jazz",)
    assert primary.calls == 1


async def test_a_chat_proposal_is_none_when_no_provider_answers(db, monkeypatch):
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: ScriptedLLM([RuntimeError("down")])
    )
    monkeypatch.setattr(profile_service, "get_fallback_llm_for_role", lambda _role: None)
    db.add(await rock_profile(db, SESSION))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    assert await profile_service.update_from_feedback(db, profile_id, "curto jazz") is None


async def test_a_chat_proposal_strips_lines_and_drops_what_it_cannot_apply(
    db, monkeypatch, caplog
):
    """Removals match shown lines whitespace-insensitively; an addition already
    shown is not added twice; a removal naming nothing shown is dropped and
    logged, without costing the valid parts."""
    llm = ScriptedLLM(
        [{"added": ["no pagode", " jazz "], "removed": ["  rock", "not shown"]}]
    )
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(
        await rock_profile(
            db, SESSION, display_text="rock \n no pagode", taste_features='{"genres": ["rock"]}'
        )
    )
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    with caplog.at_level(logging.WARNING, logger="app.services.profile_service"):
        update = await profile_service.update_from_feedback(db, profile_id, "agora curto jazz")

    assert (update.diff.added, update.diff.removed) == (("jazz",), ("rock",))
    assert dict(update.values) == {"display_text": "no pagode\njazz"}
    assert "dropped display_text removals naming nothing held: ['not shown']" in caplog.text
    # The call reads the shown summary and the four lists, never profile_text.
    prompt = "\n".join(message.content for message in llm.prompts[0])
    assert '"genres": ["rock"]' in prompt
    assert "likes rock" not in prompt


async def test_a_chat_proposal_lifts_a_liked_genre_out_of_avoid_and_into_genres(db, monkeypatch):
    """A stated like of something avoided moves it out of avoid and into genres,
    with profile_text untouched: the periodic rewrite folds it in later."""
    llm = ScriptedLLM([{
        "added": ["curte pagode"],
        "removed": [],
        "features": moves(avoid={"remove": ["pagode"]}, genres={"add": ["Pagode"]}),
    }])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(
        await rock_profile(
            db,
            SESSION,
            profile_text="likes rock, hates pagode",
            taste_features='{"genres": ["rock"], "avoid": ["sertanejo", "Pagode"]}',
        )
    )
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    update = await profile_service.update_from_feedback(db, profile_id, "acho que curto muito pagode")

    # The removal names the entry by its stored spelling; the genre is canonical.
    assert update.diff.avoid.remove == ("Pagode",)
    assert update.diff.genres.add == ("pagode",)
    assert dict(update.values) == {
        "display_text": "rock\ncurte pagode",
        "taste_features": json.dumps({"genres": ["rock", "pagode"], "avoid": ["sertanejo"]}),
    }
    assert update.diff.lines() == ["+ curte pagode", "+ genres: pagode", "- avoid: Pagode"]


async def test_a_chat_proposal_drops_terms_outside_the_vocabulary(db, monkeypatch, caplog):
    """genres and instruments are bound to the controlled vocabulary; an invented
    term is dropped and logged without costing the valid ones."""
    llm = ScriptedLLM([{
        "added": [],
        "removed": [],
        "features": moves(
            genres={"add": ["Jazz", "not-a-genre"]},
            instruments={"add": ["piano", "not-an-instrument"]},
            artists_core={"add": ["Bill Evans"]},
        ),
    }])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(await rock_profile(db, SESSION))
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    with caplog.at_level(logging.WARNING, logger="app.services.profile_service"):
        update = await profile_service.update_from_feedback(db, profile_id, "curto jazz")

    assert update.diff.genres.add == ("jazz",)
    assert update.diff.instruments.add == ("piano",)
    assert update.diff.artists_core.add == ("Bill Evans",)
    assert json.loads(dict(update.values)["taste_features"]) == {
        "genres": ["jazz"],
        "instruments": ["piano"],
        "artists_core": ["Bill Evans"],
    }
    assert "dropped off-vocabulary genres: ['not-a-genre']" in caplog.text
    assert "dropped off-vocabulary instruments: ['not-an-instrument']" in caplog.text


async def test_concurrent_profile_updates_do_not_lose_version(db):
    """Two editors load the same version; the second to apply loses with
    ProfileConflictError rather than silently overwriting the first."""
    db.add(UserProfile(user_id=SESSION, profile_text="likes rock"))
    await db.commit()

    factory = async_sessionmaker(
        db.bind, class_=AsyncSession, expire_on_commit=False
    )
    async with factory() as first_db, factory() as second_db:
        first = await profile_service.get_profile(first_db, SESSION)
        await first_db.commit()
        second = await profile_service.get_profile(second_db, SESSION)
        await second_db.commit()

        await profile_service._apply_update(
            first_db, first, {"display_text": "first edit"}, None
        )

        with pytest.raises(profile_service.ProfileConflictError):
            await profile_service._apply_update(
                second_db, second, {"display_text": "second edit"}, None
            )
        await second_db.rollback()

    stored = await profile_service.get_profile(db, SESSION)
    assert stored.display_text == "first edit"
    assert stored.profile_version == 2


async def test_full_rewrite_proposes_the_new_profile_against_the_read_version(
    db, monkeypatch
):
    """The rewrite returns a canonicalized proposal and writes nothing yet."""
    llm = ScriptedLLM(
        [
            {
                "profile_text": "now leans jazz",
                "display_text": "jazz",
                "taste_features": {"genres": ["Jazz", "Bebop"], "instruments": ["Piano"]},
            }
        ]
    )
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(
        UserProfile(
            user_id=SESSION,
            profile_text="likes rock",
            taste_features='{"genres": ["rock"]}',
            profile_version=3,
        )
    )
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))

    proposal = await profile_service.rewrite_profile(
        db, profile_id, ["stop recommending pagode"], [], []
    )

    assert proposal.expected_version == 3
    assert dict(proposal.values) == {
        "profile_text": "now leans jazz",
        "display_text": "jazz",
        "taste_features": '{"genres": ["jazz", "bebop"], "instruments": ["piano"]}',
    }
    stored = await profile_service.get_profile(db, SESSION)
    assert stored.profile_text == "likes rock"
    assert stored.profile_version == 3


async def test_no_persist_leaves_an_edit_unapplied(db, session_factory, monkeypatch):
    """NO_PERSIST must not rely on rollback to undo an in-memory edit."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: ScriptedLLM([_EDIT_ANSWER])
    )
    db.add(
        await rock_profile(
            db, SESSION, taste_features='{"genres": ["rock"]}', preferred_catalog="spotify"
        )
    )
    await db.commit()
    profile_id = await db.scalar(select(UserProfile.id).where(UserProfile.user_id == SESSION))
    record = RequestRecord(arms=requested(NO_PERSIST))
    outcome = profile_service.ProfileEditOutcome()

    profile = await profile_service.update_from_edit(
        db, profile_id, "now jazz only", record, outcome=outcome
    )

    # Nothing was written, so there is no applied edit for the caller to record.
    assert outcome.applied is None
    assert await _proposal_count(db) == 0
    assert profile.profile_text == "likes rock"
    assert profile.display_text == "rock"
    assert profile.taste_features == '{"genres": ["rock"]}'
    assert profile.preferred_catalog == "spotify"
    async with session_factory() as session:
        stored = await session.scalar(
            select(UserProfile).where(UserProfile.user_id == SESSION)
        )
    assert stored.profile_text == "likes rock"
    assert stored.display_text == "rock"
    assert stored.taste_features == '{"genres": ["rock"]}'
    assert stored.preferred_catalog == "spotify"
