"""The auto-applied rewrite trigger: which window trips it (five accepted
changes or thirty verdicts, each on its own), what anchors the next one, and
what a single run writes.
"""
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update

from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.services import profile_display, profile_service
from app.services.memory_service import MemoryService
from app.services.profile_diff import ProfileDiff
from app.services.profile_rewrite import ProfileRewriter
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService
from app.services.request_telemetry import NO_PERSIST, RequestRecord, requested

SESSION = "rewrite-trigger"


class _ScriptedLLM:
    """Profile-role stand-in: one scripted response per call, prompts recorded."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)
        self.prompts: list = []

    async def generate_json(self, messages, temperature, max_tokens=None):
        self.prompts.append(messages)
        return self._outcomes.pop(0)


class _VersionBumpingLLM:
    """Profile-role stand-in whose call lands a competing profile write."""

    def __init__(self, db):
        self._db = db

    async def generate_json(self, messages, temperature, max_tokens=None):
        await self._db.execute(
            update(UserProfile)
            .where(UserProfile.session_id == SESSION)
            .values(profile_version=9, display_text="edited elsewhere")
        )
        return {"profile_text": "now leans jazz", "display_text": "jazz"}


async def _profile(db) -> None:
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features='{"genres": ["rock"]}',
        )
    )
    await db.flush()


async def _accept(
    db,
    summary: str,
    resolved_at: datetime | None = None,
    kind: str = "chat",
    diff: dict | None = None,
) -> None:
    """One addition already accepted, as the window counts it."""
    db.add(
        ProfileProposal(
            session_id=SESSION,
            kind=kind,
            status="accepted",
            values=json.dumps({"profile_text": summary}),
            expected_version=1,
            summary=summary,
            diff=json.dumps(diff) if diff else None,
            resolved_at=resolved_at or datetime.now(timezone.utc),
        )
    )
    await db.flush()


async def _applied_rewrite(db, resolved_at: datetime) -> None:
    db.add(
        ProfileProposal(
            session_id=SESSION,
            kind="rewrite",
            status="applied",
            values="{}",
            expected_version=1,
            summary="rewritten",
            resolved_at=resolved_at,
        )
    )
    await db.flush()


async def _rate(
    db,
    count: int,
    label: str = "Song",
    sentiment: str = "positive",
    at: datetime | None = None,
) -> None:
    """`count` verdicts on fresh recommendations, optionally backdated."""
    memory = MemoryService(db)
    _, recs = await memory.save_assistant_message(
        SESSION,
        "reply",
        [
            {
                "title": f"{label} {i}",
                "artist": "Rated Artist",
                "source": "deezer",
                "external_url": "https://example.com/t",
            }
            for i in range(count)
        ],
    )
    for rec in recs:
        feedback = await memory.record_feedback(SESSION, rec.id, sentiment)
        if at is not None:
            feedback.created_at = at
    await db.flush()


async def test_four_accepted_changes_and_verdicts_short_of_the_wall_do_not_trip(db):
    for i in range(4):
        await _accept(db, f"change {i}")
    await _rate(db, 29)

    assert await ProfileRewriter(db).should_rewrite(SESSION) is False


async def test_five_accepted_changes_trip_the_trigger_on_their_own(db):
    for i in range(5):
        await _accept(db, f"change {i}")

    assert await ProfileRewriter(db).should_rewrite(SESSION) is True


async def test_direct_edits_count_toward_the_changes_trigger(db):
    """A hand edit moves the profile as much as an accepted proposal does."""
    for i in range(3):
        await _accept(db, f"change {i}")
    for i in range(2):
        await _accept(db, f"edit {i}", kind="edit")

    assert await ProfileRewriter(db).should_rewrite(SESSION) is True


async def test_an_edit_counts_once_toward_the_threshold(db):
    """The window trips on the fifth addition, not on the edit that made it four."""
    for i in range(3):
        await _accept(db, f"change {i}")
    await _accept(db, "edited by hand", kind="edit")
    rewriter = ProfileRewriter(db)

    assert await rewriter.should_rewrite(SESSION) is False

    await _accept(db, "change 3")

    assert await rewriter.should_rewrite(SESSION) is True


async def test_thirty_verdicts_trip_the_trigger_on_their_own(db):
    await _rate(db, 30)

    assert await ProfileRewriter(db).should_rewrite(SESSION) is True


async def test_the_last_applied_rewrite_anchors_the_next_window(db):
    """What an earlier rewrite already reconciled is spent."""
    before = datetime.now(timezone.utc) - timedelta(days=2)
    for i in range(5):
        await _accept(db, f"old change {i}", resolved_at=before)
    await _rate(db, 30, label="Old", at=before)
    await _applied_rewrite(db, datetime.now(timezone.utc) - timedelta(days=1))
    rewriter = ProfileRewriter(db)

    assert await rewriter.should_rewrite(SESSION) is False

    await _rate(db, 30, label="New")

    assert await rewriter.should_rewrite(SESSION) is True


async def test_a_pending_proposal_holds_the_rewrite_back(db):
    """A rewrite would strand the proposal on a version it cannot apply to."""
    await _rate(db, 30)
    await ProposalService(db).propose(
        SESSION,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary="jazz instead of rock",
    )

    assert await ProfileRewriter(db).should_rewrite(SESSION) is False


async def test_a_recorded_addition_leaves_a_pending_proposal_pending(db):
    """record_applied never waits on the user, so it must not take the open slot."""
    proposals = ProposalService(db)
    pending = await proposals.propose(
        SESSION,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary="jazz instead of rock",
    )

    recorded = await proposals.record_applied(
        SESSION,
        kind="edit",
        status="accepted",
        values={"display_text": "jazz"},
        expected_version=1,
        summary="+ jazz",
        diff=ProfileDiff(added=("jazz",)),
    )

    assert (recorded.kind, recorded.status) == ("edit", "accepted")
    assert recorded.resolved_at is not None
    assert json.loads(recorded.diff)["added"] == ["jazz"]
    assert pending.status == "pending"
    still_pending = await proposals.pending(SESSION)
    assert still_pending.id == pending.id


async def test_run_applies_the_rewrite_and_records_the_new_anchor(db, monkeypatch):
    """One run writes the profile and leaves the applied row the next window anchors on."""
    llm = _ScriptedLLM(
        [
            {
                "profile_text": "now leans jazz",
                "display_text": "jazz",
                "taste_features": {"genres": ["Jazz"]},
            }
        ]
    )
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    await _profile(db)
    await _accept(db, "stop recommending pagode")
    await _rate(db, 1, label="Loved")
    await _rate(db, 1, label="Hated", sentiment="negative")

    outcome = await ProfileRewriter(db).run(SESSION)

    assert (outcome.applied, outcome.display_text, outcome.profile_version) == (
        True, "jazz", 2
    )
    stored = await profile_service.get_profile(db, SESSION)
    assert stored.profile_text == "now leans jazz"
    assert json.loads(stored.taste_features) == {"genres": ["jazz"]}

    applied = await db.scalar(
        select(ProfileProposal).where(ProfileProposal.kind == "rewrite")
    )
    assert applied.status == "applied"
    assert applied.expected_version == 1
    assert applied.resolved_at is not None
    assert json.loads(applied.values)["display_text"] == "jazz"
    assert '+ "jazz"' in applied.summary

    prompt = "\n".join(message.content for message in llm.prompts[0])
    assert "stop recommending pagode" in prompt
    assert "Rated Artist — Loved 0" in prompt
    assert "Rated Artist — Hated 0" in prompt


async def test_run_refills_the_translation_of_a_portuguese_profile(db, monkeypatch):
    """The rewritten summary is English; the pt-BR profile shows its translation."""
    llm = _ScriptedLLM([{"profile_text": "now leans jazz", "display_text": "jazz"}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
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
    await _rate(db, 1)

    outcome = await ProfileRewriter(db).run(SESSION)

    assert (outcome.applied, outcome.display_text) == (True, "jazz em português")
    assert calls == [(["jazz"], "pt-BR")]
    stored = await profile_service.get_profile(db, SESSION)
    assert (stored.display_text, stored.display_text_pt) == ("jazz", "jazz em português")


async def test_run_hands_the_rewrite_the_accepted_lines_of_proposals_and_edits(db, monkeypatch):
    """A chat proposal and a hand edit both reach the prompt as their summary lines
    and their spelled-out list moves."""
    llm = _ScriptedLLM([{"profile_text": "now leans jazz", "display_text": "jazz"}])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    await _profile(db)
    await _accept(db, "+ jazz\n- rock", diff={"added": ["jazz"], "removed": ["rock"]})
    await _accept(
        db, "+ blues\n+ genres: blues", kind="edit",
        diff={"added": ["blues"], "features": {"genres": {"add": ["blues"]}}},
    )
    await _rate(db, 1)

    await ProfileRewriter(db).run(SESSION)

    user = llm.prompts[0][1].content
    block = user.split("<accepted_changes>\n", 1)[1].split("\n</accepted_changes>", 1)[0]
    assert block == "+ jazz\n- rock\n+ blues\nnow likes genre: blues"


async def test_a_failed_rewrite_leaves_the_profile_and_the_window_alone(db, monkeypatch):
    """A like must not fail because the profile provider is down."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([None])
    )
    monkeypatch.setattr(profile_service, "get_fallback_llm_for_role", lambda _role: None)
    await _profile(db)
    await _rate(db, 30)

    outcome = await ProfileRewriter(db).run(SESSION)

    assert (outcome.applied, outcome.display_text, outcome.profile_version) == (
        False, None, None
    )
    stored = await profile_service.get_profile(db, SESSION)
    assert (stored.profile_text, stored.profile_version) == ("likes rock", 1)
    assert await db.scalar(select(func.count()).select_from(ProfileProposal)) == 0


async def test_a_non_object_answer_falls_back_to_the_secondary_provider(db, monkeypatch):
    """Valid JSON that isn't an object (a bare list) counts as a failed attempt,
    so the fallback provider still gets a turn."""
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([[]]))
    monkeypatch.setattr(
        profile_service,
        "get_fallback_llm_for_role",
        lambda _role: _ScriptedLLM(
            [{"profile_text": "now leans jazz", "display_text": "jazz"}]
        ),
    )
    await _profile(db)
    await _rate(db, 30)

    outcome = await ProfileRewriter(db).run(SESSION)

    assert (outcome.applied, outcome.display_text) == (True, "jazz")


async def test_a_profile_edited_mid_rewrite_leaves_the_rewrite_unapplied(db, monkeypatch):
    """A rewrite written from a state the listener already left is dropped."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _VersionBumpingLLM(db)
    )
    await _profile(db)
    await _rate(db, 1)

    outcome = await ProfileRewriter(db).run(SESSION)

    assert (outcome.applied, outcome.display_text, outcome.profile_version) == (
        False, None, None
    )
    stored = await db.execute(
        select(UserProfile.profile_text, UserProfile.display_text)
        .where(UserProfile.session_id == SESSION)
    )
    assert stored.one() == ("likes rock", "edited elsewhere")
    assert await db.scalar(select(func.count()).select_from(ProfileProposal)) == 0


async def test_a_no_persist_run_spends_no_profile_call(db, monkeypatch):
    """A run that may not write must not pay for a rewrite it would throw away."""
    llm = _ScriptedLLM([])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    await _profile(db)
    await _rate(db, 1)

    outcome = await ProfileRewriter(db).run(
        SESSION, RequestRecord(arms=requested(NO_PERSIST))
    )

    assert outcome.applied is False
    assert llm.prompts == []
    stored = await profile_service.get_profile(db, SESSION)
    assert (stored.profile_text, stored.profile_version) == ("likes rock", 1)
    assert await db.scalar(select(func.count()).select_from(ProfileProposal)) == 0
