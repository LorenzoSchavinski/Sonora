"""Profile-service write paths: save, edit, the addition an applied edit records,
the version conflict between concurrent editors, the pending-proposal block, and
NO_PERSIST.
"""
import json
import logging
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import pytest

from app.api import profile as profile_api
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.services import profile_service
from app.services.memory_service import MemoryService
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService
from app.services.request_telemetry import NO_PERSIST, RequestRecord, requested

SESSION = "profile-service"


def _rewrite() -> dict:
    return {"profile_text": "now likes jazz", "display_text": "jazz"}


async def _proposal_count(db) -> int:
    return await db.scalar(select(func.count()).select_from(ProfileProposal))


_PENDING_SUMMARY = "jazz instead of rock"


async def _hold_proposal(db) -> ProfileProposal:
    """A chat proposal left pending, prepared against profile_version 1."""
    return await ProposalService(db).propose(
        SESSION,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary=_PENDING_SUMMARY,
    )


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


class _ScriptedLLM:
    """Primary stand-in: each outcome is an error to raise or a dict to serve."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)
        self.calls = 0
        self.prompts: list = []

    async def generate_json(self, messages, temperature, max_tokens=None):
        self.calls += 1
        self.prompts.append(messages)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def test_partial_profile_update_preserves_existing_fields(db):
    """save_profile merges into the row: only the given fields change, the
    rest (and the version bump) hold."""
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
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


async def test_generating_a_profile_stores_and_returns_its_language(db, monkeypatch):
    """The generation request names the language; it lands on the row and
    the response carries it back."""
    llm = _ScriptedLLM([_rewrite()])
    monkeypatch.setattr(profile_api, "get_llm_for_role", lambda _role: llm)

    result = await profile_api.generate_from_text(
        profile_api.TextProfileRequest(description="curto rock", language="pt-BR"),
        session_id=SESSION,
        db=db,
    )

    assert result["language"] == "pt-BR"
    assert "display_text is written in Brazilian Portuguese" in llm.prompts[0][0].content
    profile = await profile_service.get_profile(db, SESSION)
    assert profile.language == "pt-BR"


async def test_a_language_only_edit_is_a_plain_column_write(db, monkeypatch):
    """Switching the language says nothing about taste: no profile call, no
    addition, and the response carries the new value."""
    llm = _ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(language="pt-BR"),
        session_id=SESSION,
        db=db,
    )

    assert result["edit_status"] == "updated"
    assert result["language"] == "pt-BR"
    assert result["profile_version"] == 2
    assert llm.calls == 0
    assert await _proposal_count(db) == 0
    profile = await profile_service.get_profile(db, SESSION)
    assert profile.language == "pt-BR"


async def test_an_edit_regenerates_the_summary_in_the_language_it_switches_to(
    db, monkeypatch
):
    llm = _ScriptedLLM([_rewrite()])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="now jazz only", language="pt-BR"),
        session_id=SESSION,
        db=db,
    )

    assert result["language"] == "pt-BR"
    assert "display_text is written in Brazilian Portuguese" in llm.prompts[0][0].content


async def test_profile_edit_applies_the_rewrite_and_bumps_the_version(
    db, session_factory, monkeypatch
):
    """The edit route applies the LLM rewrite and records one accepted addition."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([_rewrite()])
    )
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="now jazz only"),
        session_id=SESSION,
        db=db,
    )

    assert result["edit_status"] == "provider"
    assert result["degraded"] is False
    assert result["profile_version"] == 2
    # One edit is one addition, and the window it feeds is nowhere near full.
    assert result["profile_rewritten"] is False
    async with session_factory() as session:
        recorded = (await session.scalars(select(ProfileProposal))).all()
    assert len(recorded) == 1
    assert (recorded[0].kind, recorded[0].status) == ("edit", "accepted")
    assert recorded[0].expected_version == 1
    assert recorded[0].resolved_at is not None
    # The summary is fed verbatim to the rewrite prompt, so it carries the diff.
    assert '+ "now jazz only"' in recorded[0].summary


async def test_an_unchanged_edit_records_no_addition(db, monkeypatch):
    """Saving the shown summary untouched costs no addition and no profile call."""
    llm = _ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="rock"),
        session_id=SESSION,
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
            session_id=SESSION, profile_text="likes rock", preferred_catalog="spotify"
        )
    )
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(preferred_catalog="deezer"),
        session_id=SESSION,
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
            session_id=SESSION, profile_text="likes rock", preferred_catalog="deezer"
        )
    )
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await profile_api.edit_profile(
            profile_api.EditProfileRequest(preferred_catalog="spotify"),
            session_id=SESSION,
            db=db,
        )

    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "catalog_disabled"
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.preferred_catalog, profile.profile_version) == ("deezer", 1)


async def test_an_unchanged_edit_with_a_catalog_flip_records_no_addition(db):
    """An empty display_text diff plus a catalog change is still a catalog-only flip."""
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            preferred_catalog="spotify",
        )
    )
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="rock", preferred_catalog="deezer"),
        session_id=SESSION,
        db=db,
    )

    assert result["edit_status"] == "updated"
    assert result["preferred_catalog"] == "deezer"
    assert await _proposal_count(db) == 0


async def test_a_pending_proposal_blocks_a_display_text_edit(db, monkeypatch):
    """The edit's version bump would strand the proposal, so it is refused whole:
    no profile write, no profile call, no addition."""
    llm = _ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.flush()
    pending = await _hold_proposal(db)
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await profile_api.edit_profile(
            profile_api.EditProfileRequest(display_text="now jazz only"),
            session_id=SESSION,
            db=db,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "pending_proposal": {
            "id": pending.id,
            "summary": _PENDING_SUMMARY,
            "added": [],
            "removed": [],
            "avoid_genres": [],
        }
    }
    assert llm.calls == 0
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.display_text, profile.profile_version) == ("rock", 1)
    assert await _proposal_count(db) == 1


async def test_a_pending_proposal_blocks_a_catalog_only_edit(db):
    """The catalog branch is refused on the same terms as the display_text one."""
    db.add(
        UserProfile(
            session_id=SESSION, profile_text="likes rock", preferred_catalog="spotify"
        )
    )
    await db.flush()
    pending = await _hold_proposal(db)
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await profile_api.edit_profile(
            profile_api.EditProfileRequest(preferred_catalog="deezer"),
            session_id=SESSION,
            db=db,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "pending_proposal": {
            "id": pending.id,
            "summary": _PENDING_SUMMARY,
            "added": [],
            "removed": [],
            "avoid_genres": [],
        }
    }
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.preferred_catalog, profile.profile_version) == ("spotify", 1)
    assert await _proposal_count(db) == 1


async def test_a_pending_proposal_blocks_regenerating_the_profile_from_text(db, monkeypatch):
    """A regenerated profile would strand the proposal exactly as an edit would,
    so the request is refused before it spends a profile call."""
    llm = _ScriptedLLM([])
    monkeypatch.setattr(profile_api, "get_llm_for_role", lambda _role: llm)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.flush()
    pending = await _hold_proposal(db)
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await profile_api.generate_from_text(
            profile_api.TextProfileRequest(description="I like jazz"),
            session_id=SESSION,
            db=db,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "pending_proposal": {
            "id": pending.id,
            "summary": _PENDING_SUMMARY,
            "added": [],
            "removed": [],
            "avoid_genres": [],
        }
    }
    assert llm.calls == 0
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.profile_text, profile.profile_version) == ("likes rock", 1)


async def test_a_pending_proposal_blocks_regenerating_the_profile_from_a_playlist(
    db, monkeypatch
):
    """Refused before the playlist is fetched: no network, no profile call."""
    async def fetch(_url):
        raise AssertionError("playlist fetched despite a pending proposal")

    monkeypatch.setattr(profile_api, "extract_tracks_from_playlist", fetch)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.flush()
    pending = await _hold_proposal(db)
    await db.commit()

    with pytest.raises(HTTPException) as raised:
        await profile_api.generate_from_playlist(
            profile_api.PlaylistProfileRequest(url="https://open.spotify.com/playlist/abc"),
            session_id=SESSION,
            db=db,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail["pending_proposal"]["id"] == pending.id
    profile = await profile_service.get_profile(db, SESSION)
    assert (profile.profile_text, profile.profile_version) == ("likes rock", 1)


@pytest.mark.parametrize("accept", [False, True])
async def test_an_edit_goes_through_once_the_proposal_is_resolved(db, monkeypatch, accept):
    """Rejecting or accepting lifts the block; an accept also bumps the version
    the edit then builds on."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([_rewrite()])
    )
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.flush()
    pending = await _hold_proposal(db)
    await db.commit()
    await ProposalService(db).confirm(SESSION, pending.id, accept, None, None)
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="now jazz only"),
        session_id=SESSION,
        db=db,
    )

    assert result["edit_status"] == "provider"
    assert result["display_text"] == "jazz"
    assert result["profile_version"] == (3 if accept else 2)


async def test_an_edit_that_fills_the_window_rewrites_the_profile(db, monkeypatch):
    """Four changes and ten verdicts are banked; this edit's own addition is the
    5th accepted change, tripping the 30-verdicts-or-5-accepted-changes window."""
    llm = _ScriptedLLM(
        [_rewrite(), {"profile_text": "reconciled taste", "display_text": "jazz and blues"}]
    )
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await _bank_window(db, accepted=4, verdicts=10)
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="now jazz only"),
        session_id=SESSION,
        db=db,
    )

    assert result["profile_rewritten"] is True
    assert result["display_text"] == "jazz and blues"
    # The edit bumped the version to 2, the rewrite that followed it to 3.
    assert result["profile_version"] == 3
    # The edit's own summary is part of what the rewrite reconciled.
    rewrite_prompt = "\n".join(message.content for message in llm.prompts[1])
    assert '+ "now jazz only"' in rewrite_prompt


async def test_profile_edit_falls_back_to_the_raw_diff_when_the_llm_fails(
    db, session_factory, monkeypatch
):
    """When the rewrite LLM raises, the user's edit still lands and is recorded."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([RuntimeError("down")])
    )
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="now jazz only"),
        session_id=SESSION,
        db=db,
    )

    assert result["edit_status"] == "raw_fallback"
    assert result["display_text"] == "now jazz only"
    async with session_factory() as session:
        recorded = (await session.scalars(select(ProfileProposal))).all()
    assert len(recorded) == 1
    assert (recorded[0].kind, recorded[0].status) == ("edit", "accepted")
    assert '+ "now jazz only"' in recorded[0].summary


async def test_a_chat_proposal_moves_only_the_display_text_lines(db, monkeypatch):
    """The prompt answers with lines: additions are cleaned and appended, a
    removal must name a shown line exactly, and the rest of the profile stays."""
    llm = _ScriptedLLM([{"added": ["  jazz ", "jazz", ""], "removed": ["rock", "not shown"]}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock\nno pagode",
            taste_features='{"genres": ["rock"]}',
        )
    )
    await db.commit()

    update = await profile_service.update_from_feedback(db, SESSION, "agora curto jazz")

    assert update.expected_version == 1
    assert dict(update.values) == {"display_text": "no pagode\njazz"}
    assert (update.added, update.removed) == (("jazz",), ("rock",))
    # The call reads the shown summary and the message, never the full profile.
    prompt = "\n".join(message.content for message in llm.prompts[0])
    assert "rock\nno pagode" in prompt and "agora curto jazz" in prompt
    assert "likes rock" not in prompt


async def test_a_chat_proposal_with_no_usable_line_is_a_noop_not_a_failure(db, monkeypatch):
    """Nothing added and a removal naming no shown line leave nothing to confirm,
    but the provider did answer, so the call is served rather than failed."""
    monkeypatch.setattr(
        profile_service,
        "get_llm_for_role",
        lambda _role: _ScriptedLLM([{"added": [], "removed": ["not shown"]}]),
    )
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.commit()
    record = RequestRecord()

    update = await profile_service.update_from_feedback(db, SESSION, "oi", record)

    assert update.is_noop
    assert update.expected_version == 1
    assert record.llm["profile"].served_model is not None


async def test_a_chat_proposal_falls_back_when_the_primary_answers_a_non_object(
    db, monkeypatch
):
    """Valid JSON that isn't an object (a bare list) counts as a failed attempt,
    so the fallback provider still gets a turn."""
    primary = _ScriptedLLM([[]])
    fallback = _ScriptedLLM([{"added": ["jazz"], "removed": []}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: primary)
    monkeypatch.setattr(profile_service, "get_fallback_llm_for_role", lambda _role: fallback)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.commit()

    update = await profile_service.update_from_feedback(db, SESSION, "agora curto jazz")

    assert update.added == ("jazz",)
    assert primary.calls == 1


async def test_a_chat_proposal_is_none_when_no_provider_answers(db, monkeypatch):
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([RuntimeError("down")])
    )
    monkeypatch.setattr(profile_service, "get_fallback_llm_for_role", lambda _role: None)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await db.commit()

    assert await profile_service.update_from_feedback(db, SESSION, "curto jazz") is None


async def test_a_chat_proposal_strips_lines_and_drops_what_it_cannot_apply(
    db, monkeypatch, caplog
):
    """Removals match shown lines whitespace-insensitively; an addition already
    shown is not added twice; a removal naming nothing shown is dropped and
    logged, without costing the valid parts."""
    llm = _ScriptedLLM(
        [{"added": ["no pagode", " jazz "], "removed": ["  rock", "not shown"]}]
    )
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(
        UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock \n no pagode")
    )
    await db.commit()

    with caplog.at_level(logging.WARNING, logger="app.services.profile_service"):
        update = await profile_service.update_from_feedback(db, SESSION, "agora curto jazz")

    assert (update.added, update.removed) == (("jazz",), ("rock",))
    assert dict(update.values) == {"display_text": "no pagode\njazz"}
    assert "dropped removals naming no shown line: ['not shown']" in caplog.text


async def test_a_chat_proposal_dedupes_blank_and_repeated_shown_lines(db, monkeypatch):
    """A dirty display_text (blank lines, a repeated line) still removes cleanly
    and does not carry the mess into the rewritten column."""
    llm = _ScriptedLLM([{"added": [], "removed": ["likes rock"]}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes jazz and rock",
            display_text="likes jazz\n\nlikes jazz\nlikes rock",
        )
    )
    await db.commit()

    update = await profile_service.update_from_feedback(db, SESSION, "não curto mais rock")

    assert dict(update.values) == {"display_text": "likes jazz"}


async def test_a_chat_proposal_appends_the_rejected_genres_to_the_avoid_list(db, monkeypatch):
    """The hard gate reads taste_features["avoid"], so a rejection is proposed as
    a features write instead of waiting for the periodic rewrite."""
    llm = _ScriptedLLM([{
        "added": ["no pagode"],
        "removed": [],
        "avoid_genres": ["Pagode", "pagode", "ambient", ""],
    }])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features='{"genres": ["rock"], "avoid": ["ambient"]}',
        )
    )
    await db.commit()

    update = await profile_service.update_from_feedback(db, SESSION, "odeio pagode")

    assert update.avoid_genres == ("pagode",)
    values = dict(update.values)
    assert values["display_text"] == "rock\nno pagode"
    assert json.loads(values["taste_features"]) == {
        "genres": ["rock"],
        "avoid": ["ambient", "pagode"],
    }


async def test_a_chat_proposal_rejecting_an_already_avoided_genre_is_a_noop(db, monkeypatch):
    """The avoid list would not move, so there is nothing for the user to confirm."""
    monkeypatch.setattr(
        profile_service,
        "get_llm_for_role",
        lambda _role: _ScriptedLLM([{"added": [], "removed": [], "avoid_genres": ["Pagode"]}]),
    )
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features='{"avoid": ["pagode"]}',
        )
    )
    await db.commit()

    update = await profile_service.update_from_feedback(db, SESSION, "odeio pagode")

    assert update.is_noop
    assert update.avoid_genres == ()


async def test_concurrent_profile_updates_do_not_lose_version(db):
    """Two editors load the same version; the second to apply loses with
    ProfileConflictError rather than silently overwriting the first."""
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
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
    llm = _ScriptedLLM(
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
            session_id=SESSION,
            profile_text="likes rock",
            taste_features='{"genres": ["rock"]}',
            profile_version=3,
        )
    )
    await db.commit()

    proposal = await profile_service.rewrite_profile(
        db, SESSION, ["stop recommending pagode"], [], []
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


async def test_full_rewrite_falls_back_when_the_primary_answers_a_non_object(
    db, monkeypatch
):
    """Valid JSON that isn't an object (a bare list) counts as a failed attempt,
    so the fallback provider still gets a turn."""
    primary = _ScriptedLLM([[]])
    fallback = _ScriptedLLM([{"profile_text": "now leans jazz", "display_text": "jazz"}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: primary)
    monkeypatch.setattr(profile_service, "get_fallback_llm_for_role", lambda _role: fallback)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.commit()

    proposal = await profile_service.rewrite_profile(db, SESSION, ["curto jazz"], [], [])

    assert dict(proposal.values)["profile_text"] == "now leans jazz"
    assert primary.calls == 1


async def test_full_rewrite_refuses_an_empty_profile_text(db, monkeypatch):
    """A blank profile_text would bump the version onto a profile that says nothing."""
    monkeypatch.setattr(
        profile_service,
        "get_llm_for_role",
        lambda _role: _ScriptedLLM([{"profile_text": "   ", "display_text": "jazz"}]),
    )
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.commit()

    assert await profile_service.rewrite_profile(db, SESSION, ["curto jazz"], [], []) is None


async def test_full_rewrite_hands_the_llm_the_changes_and_the_rated_tracks(
    db, monkeypatch
):
    """The accepted changes and both sides of the feedback reach the prompt."""
    llm = _ScriptedLLM([{"profile_text": "now leans jazz"}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.commit()

    await profile_service.rewrite_profile(
        db,
        SESSION,
        ["stop recommending pagode"],
        ["Bill Evans — Waltz for Debby [jazz]"],
        ["Zeca Pagodinho — Deixa a Vida Me Levar [pagode]"],
    )

    text = "\n".join(message.content for message in llm.prompts[0])
    assert "likes rock" in text
    assert "stop recommending pagode" in text
    assert "Bill Evans — Waltz for Debby [jazz]" in text
    assert "Zeca Pagodinho — Deixa a Vida Me Levar [pagode]" in text


async def test_no_persist_leaves_an_edit_rewrite_unapplied(
    db, session_factory, monkeypatch
):
    """NO_PERSIST must not rely on rollback to undo an in-memory rewrite."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([_rewrite()])
    )
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features='{"genres": ["rock"]}',
            preferred_catalog="spotify",
        )
    )
    await db.commit()
    record = RequestRecord(arms=requested(NO_PERSIST))
    outcome = profile_service.ProfileEditOutcome()

    profile = await profile_service.update_from_edit(
        db, SESSION, "now jazz only", record, outcome=outcome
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
            select(UserProfile).where(UserProfile.session_id == SESSION)
        )
    assert stored.profile_text == "likes rock"
    assert stored.display_text == "rock"
    assert stored.taste_features == '{"genres": ["rock"]}'
    assert stored.preferred_catalog == "spotify"
