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
from app.services.profile_diff import TASTE_LISTS, ProfileDiff, moves_between
from app.services.profile_display import display_lines, english_edit, shown_diff
from app.services.profile_service import (
    ProfileConflictError,
    ProfileUpdate,
    _apply_update,
    _canonical_taste_features,
    _diff_lines,
    _stored_features,
    _taste_lists,
    get_profile,
)
from app.services.request_telemetry import RequestRecord
from app.services.taste_lists import UnknownTermsError, normalize_list, unknown_terms


class ProposalNotFound(Exception):
    """No pending proposal with that id belongs to the session."""


class EditedValues(BaseModel):
    """The user's edits to a proposal, applied over its values on accept: the
    display_text and the taste lists; profile_text and the brief stay the LLM's."""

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

    @field_validator(*TASTE_LISTS)
    @classmethod
    def _normalize_terms(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else normalize_list(value)

    @model_validator(mode="after")
    def _has_an_edit(self) -> "EditedValues":
        if all(getattr(self, name) is None for name in ("display_text", *TASTE_LISTS)):
            raise ValueError("edited must change at least one field")
        return self


async def _merge_edited(
    values: dict[str, object],
    edited: EditedValues,
    profile: UserProfile,
    proposed_avoid: Sequence[str],
) -> dict[str, object]:
    merged = dict(values)
    if edited.display_text is not None:
        # A pt-BR user edits the translation; English stays the canonical.
        _, display = await english_edit(profile, display_lines(edited.display_text))
        merged |= display
    lists = edited.model_dump(exclude_none=True, exclude={"display_text"})
    if lists:
        terms = unknown_terms(lists.get("genres", ()), lists.get("instruments", ()))
        if terms:
            raise UnknownTermsError(terms)
        # A proposal carrying no taste_features merges onto the profile's current
        # lists; an empty base would erase the ones the edit does not name.
        features = _stored_features(merged.get("taste_features", profile.taste_features))
        if "avoid" in lists:
            # The rejection the user just stated survives their rewrite of the list.
            lists["avoid"] = list(dict.fromkeys([*lists["avoid"], *proposed_avoid]))
        merged["taste_features"] = json.dumps(
            _canonical_taste_features({**features, **lists})
        )
    return merged


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _applied_diff(profile: UserProfile, values: dict[str, object]) -> ProfileDiff:
    """What an edited accept changes against the profile, as the log claims it."""
    shown = profile.display_text or ""
    before = _diff_lines(shown.splitlines())
    after = _diff_lines(values.get("display_text", shown).splitlines())
    old_lists = _taste_lists(_stored_features(profile.taste_features))
    new_lists = _taste_lists(_stored_features(values.get("taste_features", profile.taste_features)))
    lines = moves_between(before, after)
    return ProfileDiff(
        added=lines.add,
        removed=lines.remove,
        **{name: moves_between(old_lists[name], new_lists[name]) for name in TASTE_LISTS},
    )


def stored_diff(proposal: ProfileProposal) -> ProfileDiff:
    """The diff as the proposal holds it, English."""
    return ProfileDiff.from_json(json.loads(proposal.diff) if proposal.diff else {})


def proposal_fields(proposal: ProfileProposal, shown: ProfileDiff) -> dict:
    """The proposal as the client sees it: its diff in the profile's shown language."""
    return {"id": proposal.id, "summary": proposal.summary, **shown.as_json()}


async def pending_fields(proposal: ProfileProposal, profile: UserProfile | None) -> dict:
    """proposal_fields for a proposal read back while it awaits the user; with no
    profile to read it in, the diff stays English."""
    return proposal_fields(proposal, await shown_diff(profile, stored_diff(proposal)))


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
            diff=json.dumps(update_.diff.as_json()),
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
        diff: ProfileDiff | None = None,
    ) -> ProfileProposal:
        """Record a change that already reached the profile, leaving any pending
        proposal untouched. A rewrite carries no diff. Commit is the caller's."""
        proposal = ProfileProposal(
            session_id=session_id,
            kind=kind,
            status=status,
            values=json.dumps(values),
            expected_version=expected_version,
            summary=summary,
            diff=json.dumps(diff.as_json()) if diff is not None else None,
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
            values = await _merge_edited(
                values, edited, profile, stored_diff(proposal).avoid.add
            )
            # The stored diff is the LLM's; the edit may have dropped parts of it.
            proposal.diff = json.dumps(_applied_diff(profile, values).as_json())
        await _apply_update(self.db, profile, values, record, commit=False)
        proposal.status = "accepted"
        proposal.resolved_at = _utc_now()
        return proposal
