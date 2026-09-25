"""Profile changes held until the user accepts, edits, or rejects them."""
import json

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
from app.services.profile_display import (
    display_lines,
    english_edit,
    shown_diff,
    shown_lines,
)
from app.services.profile_service import (
    ProfileConflictError,
    ProfileUpdate,
    apply_update,
    canonical_taste_features,
    diff_lines,
    feature_lists,
    stored_features,
)
from app.services.request_telemetry import RequestRecord
from app.services.taste_lists import UnknownTermsError, normalize_list, unknown_terms
from app.utc_time import utc_now


class ProposalNotFound(Exception):
    """No pending proposal with that id belongs to the profile."""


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
    diff: ProfileDiff,
) -> dict[str, object]:
    lists = edited.model_dump(exclude_none=True, exclude={"display_text"})
    # Checked before the display_text edit, so a refused save costs no translation.
    terms = unknown_terms(lists.get("genres", ()), lists.get("instruments", ()))
    if terms:
        raise UnknownTermsError(terms)
    merged = dict(values)
    if edited.display_text is not None:
        # A pt-BR user edits the card's translation; the proposal's own lines map back
        # to its English, so only lines the user typed are translated.
        english = values.get("display_text", profile.display_text)
        proposed = shown_lines(profile, english, diff, await shown_diff(profile, diff))
        _, display = await english_edit(
            profile, display_lines(edited.display_text), proposed.items()
        )
        merged |= display
    if lists:
        # A proposal carrying no taste_features merges onto the profile's current
        # lists; an empty base would erase the ones the edit does not name.
        features = stored_features(merged.get("taste_features", profile.taste_features))
        merged["taste_features"] = json.dumps(
            canonical_taste_features({**features, **lists})
        )
    return merged


def _applied_diff(profile: UserProfile, values: dict[str, object]) -> ProfileDiff:
    """What an edited accept changes against the profile, as the log claims it."""
    shown = profile.display_text or ""
    before = diff_lines(shown.splitlines())
    after = diff_lines(values.get("display_text", shown).splitlines())
    old_lists = feature_lists(stored_features(profile.taste_features))
    new_lists = feature_lists(stored_features(values.get("taste_features", profile.taste_features)))
    lines = moves_between(before, after)
    return ProfileDiff(
        added=lines.add,
        removed=lines.remove,
        **{name: moves_between(old_lists[name], new_lists[name]) for name in TASTE_LISTS},
    )


def stored_diff(proposal: ProfileProposal) -> ProfileDiff:
    """The diff as the proposal holds it, English."""
    return ProfileDiff.from_json(json.loads(proposal.diff) if proposal.diff else {})


def _proposed(proposal: ProfileProposal, profile: UserProfile, shown: ProfileDiff) -> dict:
    """The summary and taste lists the profile holds if the proposal is accepted as is,
    from its stored values; the summary in the profile's shown language."""
    values = json.loads(proposal.values)
    english = values.get("display_text", profile.display_text)
    features = stored_features(values.get("taste_features", profile.taste_features))
    return {
        "display_text": "\n".join(
            shown_lines(profile, english, stored_diff(proposal), shown).values()
        ),
        **feature_lists(features),
    }


def proposal_fields(proposal: ProfileProposal, profile: UserProfile, shown: ProfileDiff) -> dict:
    """The proposal as the client sees it: its diff in the profile's shown language
    and the values an as-is accept lands on."""
    return {
        "id": proposal.id,
        "summary": proposal.summary,
        **shown.as_json(),
        "proposed": _proposed(proposal, profile, shown),
    }


async def pending_fields(proposal: ProfileProposal, profile: UserProfile) -> dict:
    """proposal_fields for a proposal read back while it awaits the user, plus the
    chat to answer it in."""
    shown = await shown_diff(profile, stored_diff(proposal))
    return proposal_fields(proposal, profile, shown) | {
        "conversation_id": proposal.conversation_id
    }


class ProposalService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def pending(self, profile_id: int) -> ProfileProposal | None:
        return await self.db.scalar(
            select(ProfileProposal)
            .where(
                ProfileProposal.profile_id == profile_id,
                ProfileProposal.status == "pending",
            )
            .order_by(ProfileProposal.id.desc())
        )

    async def propose(
        self,
        profile_id: int,
        update_: ProfileUpdate,
        kind: ProposalKind,
        summary: str,
        conversation_id: int | None = None,
    ) -> ProfileProposal:
        """Hold a new pending proposal, superseding the profile's current one.
        Commit is the caller's."""
        await self.db.execute(
            update(ProfileProposal)
            .where(
                ProfileProposal.profile_id == profile_id,
                ProfileProposal.status == "pending",
            )
            .values(status="superseded", resolved_at=utc_now())
        )
        proposal = ProfileProposal(
            profile_id=profile_id,
            kind=kind,
            status="pending",
            values=json.dumps(dict(update_.values)),
            expected_version=update_.expected_version,
            summary=summary,
            diff=json.dumps(update_.diff.as_json()),
            conversation_id=conversation_id,
        )
        self.db.add(proposal)
        await self.db.flush()
        return proposal

    async def record_applied(
        self,
        profile_id: int,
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
            profile_id=profile_id,
            kind=kind,
            status=status,
            values=json.dumps(values),
            expected_version=expected_version,
            summary=summary,
            diff=json.dumps(diff.as_json()) if diff is not None else None,
            resolved_at=utc_now(),
        )
        self.db.add(proposal)
        await self.db.flush()
        return proposal

    async def confirm(
        self,
        profile_id: int,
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
                ProfileProposal.profile_id == profile_id,
                ProfileProposal.status == "pending",
            )
        )
        if proposal is None:
            raise ProposalNotFound(f"no pending proposal {proposal_id} for this profile")
        if not accept:
            proposal.status = "rejected"
            proposal.resolved_at = utc_now()
            return proposal

        profile = await self.db.get(UserProfile, profile_id)
        if profile is None or profile.profile_version != proposal.expected_version:
            raise ProfileConflictError(
                f"profile {profile_id!r} changed since proposal {proposal_id} was prepared"
            )
        values = json.loads(proposal.values)
        if edited is not None:
            values = await _merge_edited(values, edited, profile, stored_diff(proposal))
            # The stored diff is the LLM's; the edit may have dropped parts of it.
            proposal.diff = json.dumps(_applied_diff(profile, values).as_json())
        await apply_update(self.db, profile, values, record, commit=False)
        proposal.status = "accepted"
        proposal.resolved_at = utc_now()
        return proposal
