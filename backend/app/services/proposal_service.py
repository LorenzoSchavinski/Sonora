"""Profile changes held until the user accepts, edits, or rejects them."""
import json
from collections.abc import Sequence
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile import UserProfile
from app.models.profile_proposal import (
    ProfileProposal,
    ProposalKind,
    ResolvedProposalStatus,
)
from app.services.profile_service import (
    ProfileConflictError,
    ProfileUpdate,
    _apply_update,
    _canonical_taste_features,
    _diff_lines,
    get_profile,
)
from app.services.request_telemetry import RequestRecord

# The taste_features lists an accepting user may rewrite; the rest stays the LLM's.
EDITABLE_TASTE_LISTS = ("genres", "instruments", "artists_core", "avoid")


class ProposalNotFound(Exception):
    """No pending proposal with that id belongs to the session."""


class EditedValues(BaseModel):
    """The user's edits to a proposal, applied over its values on accept."""

    # profile_text and recommendation_brief are not the user's to edit.
    model_config = ConfigDict(extra="forbid")

    display_text: str | None = None
    genres: list[str] | None = None
    instruments: list[str] | None = None
    artists_core: list[str] | None = None
    avoid: list[str] | None = None

    @field_validator("display_text")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("display_text must not be blank")
        return stripped

    @field_validator(*EDITABLE_TASTE_LISTS)
    @classmethod
    def _strip_terms(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [term.strip() for term in value if term.strip()]

    @model_validator(mode="after")
    def _has_an_edit(self) -> "EditedValues":
        if all(getattr(self, name) is None for name in ("display_text", *EDITABLE_TASTE_LISTS)):
            raise ValueError("edited must change at least one field")
        return self


def _avoid_list(taste_features: object) -> list[str]:
    """The avoid list held in a stored taste_features JSON string."""
    features = json.loads(taste_features) if isinstance(taste_features, str) else {}
    return _diff_lines(features.get("avoid"))


def _merge_edited(
    values: dict[str, object],
    edited: EditedValues,
    profile: UserProfile,
    proposed_avoid: Sequence[str],
) -> dict[str, object]:
    merged = dict(values)
    if edited.display_text is not None:
        merged["display_text"] = edited.display_text
    lists = edited.model_dump(exclude_none=True, exclude={"display_text"})
    if lists:
        # A proposal carrying no taste_features merges onto the profile's current
        # lists; an empty base would erase the ones the edit does not name.
        stored = merged.get("taste_features", profile.taste_features)
        features = json.loads(stored) if isinstance(stored, str) else {}
        if "avoid" in lists:
            # The rejection the user just stated survives their rewrite of the list.
            lists["avoid"] = list(dict.fromkeys([*lists["avoid"], *proposed_avoid]))
        merged["taste_features"] = json.dumps(
            _canonical_taste_features({**features, **lists})
        )
    return merged


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _line_diff(before: str, after: str) -> dict[str, list[str]]:
    """The display_text lines an accept adds and removes, as the log claims them."""
    old = list(dict.fromkeys(line.strip() for line in before.splitlines() if line.strip()))
    new = list(dict.fromkeys(line.strip() for line in after.splitlines() if line.strip()))
    return {
        "added": [line for line in new if line not in old],
        "removed": [line for line in old if line not in new],
    }


def proposal_fields(proposal: ProfileProposal) -> dict:
    """The proposal as the client sees it; a recorded edit carries no diff."""
    diff = json.loads(proposal.diff) if proposal.diff else {}
    return {
        "id": proposal.id,
        "summary": proposal.summary,
        "added": diff.get("added", []),
        "removed": diff.get("removed", []),
        "avoid_genres": diff.get("avoid_genres", []),
    }


class ProposalService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def pending(self, session_id: str) -> ProfileProposal | None:
        return await self.db.scalar(
            select(ProfileProposal)
            .where(
                ProfileProposal.session_id == session_id,
                ProfileProposal.status == "pending",
            )
            .order_by(ProfileProposal.id.desc())
        )

    async def propose(
        self,
        session_id: str,
        update_: ProfileUpdate,
        kind: ProposalKind,
        summary: str,
    ) -> ProfileProposal:
        """Hold a new pending proposal, superseding the session's current one.
        Commit is the caller's."""
        await self.db.execute(
            update(ProfileProposal)
            .where(
                ProfileProposal.session_id == session_id,
                ProfileProposal.status == "pending",
            )
            .values(status="superseded", resolved_at=_utc_now())
        )
        proposal = ProfileProposal(
            session_id=session_id,
            kind=kind,
            status="pending",
            values=json.dumps(dict(update_.values)),
            expected_version=update_.expected_version,
            summary=summary,
            diff=json.dumps({
                "added": list(update_.added),
                "removed": list(update_.removed),
                "avoid_genres": list(update_.avoid_genres),
            }),
        )
        self.db.add(proposal)
        await self.db.flush()
        return proposal

    async def record_applied(
        self,
        session_id: str,
        *,
        kind: ProposalKind,
        status: ResolvedProposalStatus,
        values: dict[str, object],
        expected_version: int,
        summary: str,
    ) -> ProfileProposal:
        """Record a change that already reached the profile, leaving any pending
        proposal untouched. Commit is the caller's."""
        proposal = ProfileProposal(
            session_id=session_id,
            kind=kind,
            status=status,
            values=json.dumps(values),
            expected_version=expected_version,
            summary=summary,
            resolved_at=_utc_now(),
        )
        self.db.add(proposal)
        await self.db.flush()
        return proposal

    async def confirm(
        self,
        session_id: str,
        proposal_id: int,
        accept: bool,
        edited: EditedValues | None,
        record: RequestRecord | None,
    ) -> ProfileProposal:
        """Resolve a pending proposal: reject, or apply its (edited) values
        through the profile CAS. Commit is the caller's."""
        proposal = await self.db.scalar(
            select(ProfileProposal).where(
                ProfileProposal.id == proposal_id,
                ProfileProposal.session_id == session_id,
                ProfileProposal.status == "pending",
            )
        )
        if proposal is None:
            raise ProposalNotFound(f"no pending proposal {proposal_id} for this session")
        if not accept:
            proposal.status = "rejected"
            proposal.resolved_at = _utc_now()
            return proposal

        profile = await get_profile(self.db, session_id)
        if profile is None or profile.profile_version != proposal.expected_version:
            raise ProfileConflictError(
                f"profile {session_id!r} changed since proposal {proposal_id} was prepared"
            )
        values = json.loads(proposal.values)
        if edited is not None:
            stored_diff = json.loads(proposal.diff) if proposal.diff else {}
            before_avoid = _avoid_list(profile.taste_features)
            values = _merge_edited(
                values, edited, profile, stored_diff.get("avoid_genres", [])
            )
            # The stored diff is the LLM's; the edit may have dropped lines of it.
            before = profile.display_text or ""
            proposal.diff = json.dumps(
                _line_diff(before, values.get("display_text", before))
                | {
                    "avoid_genres": [
                        genre
                        for genre in _avoid_list(values.get("taste_features"))
                        if genre not in before_avoid
                    ]
                }
            )
        await _apply_update(self.db, profile, values, record, commit=False)
        proposal.status = "accepted"
        proposal.resolved_at = _utc_now()
        return proposal
