"""The auto-applied rewrite trigger: which window trips it (five accepted changes or thirty
verdicts, each on its own), what anchors the next one, and what a single run writes."""
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update

from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.services import profile_service
from app.services.memory_service import MemoryService
from app.services.profile_diff import ProfileDiff
from app.services.profile_rewrite import ProfileRewriter
from app.services.profile_service import ProfileUpdate
from app.services.proposal_service import ProposalService
from tests._profile_helpers import ScriptedLLM, delivered_reply, rock_profile

SESSION = "rewrite-trigger"


class _VersionBumpingLLM:
    """Profile-role stand-in whose call lands a competing profile write."""

    def __init__(self, db):
        self._db = db

    async def generate_json(self, messages, temperature, max_tokens=None, *, response_format=None):
        await self._db.execute(
            update(UserProfile)
            .where(UserProfile.user_id == SESSION)
            .values(profile_version=9, display_text="edited elsewhere")
        )
        return {"profile_text": "now leans jazz", "display_text": "jazz"}


async def _profile(db, **fields) -> int:
    profile = await rock_profile(db, SESSION, **{"taste_features": '{"genres": ["rock"]}', **fields})
    db.add(profile)
    await db.flush()
    return profile.id


async def _accept(
    db,
    profile_id: int,
    summary: str,
    resolved_at: datetime | None = None,
    kind: str = "chat",
    diff: dict | None = None,
) -> None:
    """One addition already accepted, as the window counts it."""
    db.add(
        ProfileProposal(
            profile_id=profile_id,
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


async def _applied_rewrite(db, profile_id: int, resolved_at: datetime) -> None:
    db.add(
        ProfileProposal(
            profile_id=profile_id,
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
    profile_id: int,
    count: int,
    label: str = "Song",
    sentiment: str = "positive",
    at: datetime | None = None,
) -> None:
    """`count` verdicts on fresh recommendations, optionally backdated."""
    memory = MemoryService(db)
    _, recs = await delivered_reply(
        db,
        profile_id,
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
        feedback = await memory.record_feedback(profile_id, rec.id, sentiment)
        if at is not None:
            feedback.created_at = at
    await db.flush()


async def test_four_accepted_changes_and_verdicts_short_of_the_wall_do_not_trip(db, profile_id):
    for i in range(4):
        await _accept(db, profile_id, f"change {i}")
    await _rate(db, profile_id, 29)

    assert await ProfileRewriter(db).should_rewrite(profile_id) is False


async def test_an_edit_counts_once_toward_the_threshold(db, profile_id):
    """The window trips on the fifth addition, not on the edit that made it four."""
    for i in range(3):
        await _accept(db, profile_id, f"change {i}")
    await _accept(db, profile_id, "edited by hand", kind="edit")
    rewriter = ProfileRewriter(db)

    assert await rewriter.should_rewrite(profile_id) is False

    await _accept(db, profile_id, "change 3")

    assert await rewriter.should_rewrite(profile_id) is True


async def test_thirty_verdicts_trip_the_trigger_on_their_own(db, profile_id):
    await _rate(db, profile_id, 30)

    assert await ProfileRewriter(db).should_rewrite(profile_id) is True


async def test_the_verdict_before_the_wall_announces_the_rewrite(db, profile_id):
    """The client shows the rewrite card from the moment it sends the tripping verdict."""
    await _rate(db, profile_id, 28)
    rewriter = ProfileRewriter(db)

    assert await rewriter.should_rewrite(profile_id, added_verdicts=1) is False

    await _rate(db, profile_id, 1, label="Last")

    assert await rewriter.should_rewrite(profile_id, added_verdicts=1) is True
    assert await rewriter.should_rewrite(profile_id) is False


async def test_the_last_applied_rewrite_anchors_the_next_window(db, profile_id):
    """What an earlier rewrite already reconciled is spent."""
    before = datetime.now(timezone.utc) - timedelta(days=2)
    for i in range(5):
        await _accept(db, profile_id, f"old change {i}", resolved_at=before)
    await _rate(db, profile_id, 30, label="Old", at=before)
    await _applied_rewrite(db, profile_id, datetime.now(timezone.utc) - timedelta(days=1))
    rewriter = ProfileRewriter(db)

    assert await rewriter.should_rewrite(profile_id) is False

    await _rate(db, profile_id, 30, label="New")

    assert await rewriter.should_rewrite(profile_id) is True


async def test_a_pending_proposal_holds_the_rewrite_back(db, profile_id):
    """A rewrite would strand the proposal on a version it cannot apply to."""
    await _rate(db, profile_id, 30)
    await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary="jazz instead of rock",
    )

    assert await ProfileRewriter(db).should_rewrite(profile_id) is False


async def test_a_recorded_addition_leaves_a_pending_proposal_pending(db, profile_id):
    """record_applied never waits on the user, so it must not take the open slot."""
    proposals = ProposalService(db)
    pending = await proposals.propose(
        profile_id,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary="jazz instead of rock",
    )

    recorded = await proposals.record_applied(
        profile_id,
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
    still_pending = await proposals.pending(profile_id)
    assert still_pending.id == pending.id


async def test_run_applies_the_rewrite_and_records_the_new_anchor(db, monkeypatch):
    """One run writes the profile, keeping the stored avoid list whatever the
    answer says, and leaves the applied row the next window anchors on."""
    llm = ScriptedLLM(
        [
            {
                "profile_text": "now leans jazz",
                "display_text": "jazz",
                "taste_features": {"genres": ["Jazz"], "avoid": ["pagode"]},
            }
        ]
    )
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    profile_id = await _profile(db)
    await _accept(db, profile_id, "stop recommending pagode")
    await _rate(db, profile_id, 1, label="Loved")
    await _rate(db, profile_id, 1, label="Hated", sentiment="negative")

    outcome = await ProfileRewriter(db).run(profile_id)

    assert (outcome.applied, outcome.display_text, outcome.profile_version) == (
        True, "jazz", 2
    )
    stored = await profile_service.get_profile(db, SESSION)
    assert stored.profile_text == "now leans jazz"
    assert json.loads(stored.taste_features) == {"genres": ["jazz"], "avoid": []}

    applied = await db.scalar(
        select(ProfileProposal).where(ProfileProposal.kind == "rewrite")
    )
    assert applied.status == "applied"
    assert applied.expected_version == 1
    assert applied.resolved_at is not None
    assert json.loads(applied.values)["display_text"] == "jazz"
    assert '+ "jazz"' in applied.summary

    prompt = "\n".join(message.content for message in llm.prompts[0])
    assert "<current_display_text>\nrock\n</current_display_text>" in prompt
    assert "stop recommending pagode" in prompt
    assert "Rated Artist — Loved 0" in prompt
    assert "Rated Artist — Hated 0" in prompt


async def test_run_keeps_the_lines_and_list_moves_of_the_hand_edits(db, monkeypatch):
    """The LLM may drop what a chat proposal moved, but a hand edit is the user's
    explicit choice: every edit's lines and moves are re-applied."""
    llm = ScriptedLLM([{
        "profile_text": "now leans jazz",
        "display_text": "jazz",
        "taste_features": {"genres": ["Jazz", "Rock"], "avoid": []},
    }])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    profile_id = await _profile(
        db,
        display_text="rock\nloves blues",
        taste_features='{"genres": ["metal", "blues"], "avoid": ["pagode"]}',
    )
    await _accept(
        db, profile_id, "+ loves blues\n+ genres: blues\n+ avoid: pagode", kind="edit",
        resolved_at=datetime.now(timezone.utc) - timedelta(days=2),
        diff={
            "added": ["loves blues"],
            "features": {"genres": {"add": ["blues"]}, "avoid": {"add": ["pagode"]}},
        },
    )
    await _applied_rewrite(db, profile_id, datetime.now(timezone.utc) - timedelta(days=1))
    await _accept(db, profile_id, "+ genres: metal", diff={"features": {"genres": {"add": ["metal"]}}})
    await _accept(
        db, profile_id, "- genres: rock", kind="edit",
        diff={"features": {"genres": {"remove": ["rock"]}}},
    )
    await _rate(db, profile_id, 1)

    outcome = await ProfileRewriter(db).run(profile_id)

    assert outcome.applied is True
    stored = await profile_service.get_profile(db, SESSION)
    assert stored.display_text == "jazz\nloves blues"
    assert json.loads(stored.taste_features) == {
        "genres": ["jazz", "blues"], "avoid": ["pagode"],
    }


async def test_run_leaves_a_hand_edit_undone_by_a_later_change_undone(db, monkeypatch):
    """A later accepted change outranks an older hand edit, so the rewrite must
    not bring back what that change took out."""
    llm = ScriptedLLM([{
        "profile_text": "likes rock",
        "display_text": "rock",
        "taste_features": {"genres": ["Rock"]},
    }])
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: llm)
    profile_id = await _profile(db)
    await _accept(
        db, profile_id, "+ genres: metal", kind="edit",
        diff={"features": {"genres": {"add": ["metal"]}}},
    )
    await _accept(
        db, profile_id, "- genres: metal", diff={"features": {"genres": {"remove": ["metal"]}}},
    )

    outcome = await ProfileRewriter(db).run(profile_id)

    assert outcome.applied is True
    stored = await profile_service.get_profile(db, SESSION)
    assert json.loads(stored.taste_features) == {"genres": ["rock"], "avoid": []}


async def test_a_failed_rewrite_leaves_the_profile_and_the_window_alone(db, monkeypatch):
    """A like must not fail because the profile provider is down."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: ScriptedLLM([None])
    )
    monkeypatch.setattr(profile_service, "get_fallback_llm_for_role", lambda _role: None)
    profile_id = await _profile(db)
    await _rate(db, profile_id, 30)

    outcome = await ProfileRewriter(db).run(profile_id)

    assert (outcome.applied, outcome.display_text, outcome.profile_version) == (
        False, None, None
    )
    stored = await profile_service.get_profile(db, SESSION)
    assert (stored.profile_text, stored.profile_version) == ("likes rock", 1)
    assert await db.scalar(select(func.count()).select_from(ProfileProposal)) == 0


async def test_a_profile_edited_mid_rewrite_leaves_the_rewrite_unapplied(db, monkeypatch):
    """A rewrite written from a state the listener already left is dropped."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _VersionBumpingLLM(db)
    )
    profile_id = await _profile(db)
    await _rate(db, profile_id, 1)

    outcome = await ProfileRewriter(db).run(profile_id)

    assert (outcome.applied, outcome.display_text, outcome.profile_version) == (
        False, None, None
    )
    stored = await db.execute(
        select(UserProfile.profile_text, UserProfile.display_text)
        .where(UserProfile.user_id == SESSION)
    )
    assert stored.one() == ("likes rock", "edited elsewhere")
    assert await db.scalar(select(func.count()).select_from(ProfileProposal)) == 0
