import asyncio
import difflib
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Mapping, Sequence

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.llm.prompts.profile_prompt import (
    PROFILE_DIFF_RESPONSE_FORMAT,
    PROFILE_RESPONSE_FORMAT,
    build_profile_rewrite_prompt,
    build_profile_update_prompt_feedback,
)
from app.llm.prompts.taste_vocab import TASTE_VOCABS, canonical_taste_term
from app.llm.base import LLMMessage, is_retryable, retry_delay_seconds
from app.llm.fallback_telemetry import record_fallback
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.models.profile import UserProfile
from app.services.profile_diff import (
    TASTE_LISTS,
    FeatureMoves,
    ProfileDiff,
    apply_moves,
    moves_between,
)
from app.services.profile_display import (
    display_lines,
    drop_artist_list_lines,
    english_edit,
    shown_display_text,
    strip_emphasis,
    translation_values,
)
from app.services.proposal_history import AcceptedChange, accepted_changes_since
from app.services.request_telemetry import (
    LLMStage,
    RequestRecord,
    llm_stage,
    served,
)

logger = logging.getLogger(__name__)

# Flat wait before the one retry when the provider names no Retry-After.
_RETRY_BACKOFF_SECONDS = 0.2

# The empty diff: every changed line was blank/whitespace-only.
_NO_CHANGES = "No changes detected."

# Thinking models spend part of the budget on reasoning before the short proposal.
_FEEDBACK_MAX_TOKENS = 2048
# Heads the rendered line edit the update prompt reads as the stated change.
_EDIT_CHANGE_HEADING = "The user edited their summary by hand (+ added line, - removed line):"
# A full rewrite emits every field from scratch, so it needs more room.
_REWRITE_MAX_TOKENS = 4096

ProfileEditStatus = Literal["provider", "raw_fallback", "updated", "unchanged"]


@dataclass(frozen=True)
class AppliedEdit:
    """A display_text edit that landed, for the caller to record."""

    values: dict[str, object]
    expected_version: int
    diff: ProfileDiff


@dataclass
class ProfileEditOutcome:
    status: ProfileEditStatus | None = None
    # Set only when a display_text edit was actually written; None for unchanged
    # edits and preference-only flips.
    applied: AppliedEdit | None = None

    @property
    def degraded(self) -> bool:
        return self.status == "raw_fallback"


@dataclass(frozen=True)
class ProfileUpdate:
    """A sparse profile rewrite, held as a proposal until the caller applies it.
    diff is what a chat proposal changes, from which its values were computed."""

    expected_version: int
    values: tuple[tuple[str, str], ...]
    diff: ProfileDiff = ProfileDiff()

    @property
    def is_noop(self) -> bool:
        """The LLM answered and found nothing durable to change."""
        return not self.values


class ProfileConflictError(Exception):
    """A profile changed after this update read its version."""


def _artists_core(features: object) -> list[str]:
    """An answer's core-artist names, against which its summary lines are checked."""
    return diff_lines(features.get("artists_core")) if isinstance(features, dict) else []


def _accepted_values(data: Mapping[str, object]) -> dict[str, object]:
    values: dict[str, object] = {}
    profile_text = data.get("profile_text")
    if isinstance(profile_text, str) and profile_text.strip():
        values["profile_text"] = profile_text
    display_text = data.get("display_text")
    if isinstance(display_text, str) and display_text.strip():
        values["display_text"] = "\n".join(
            drop_artist_list_lines(
                strip_emphasis(display_text).splitlines(),
                _artists_core(data.get("taste_features")),
            )
        )
    features = data.get("taste_features")
    if isinstance(features, dict):
        values["taste_features"] = json.dumps(canonical_taste_features(features))
    return values


def canonical_taste_features(features: dict) -> dict:
    normalized = dict(features)
    for field in ("genres", "instruments"):
        if field not in normalized:
            continue
        terms = normalized[field]
        if not isinstance(terms, list):
            normalized[field] = []
            continue
        seen: set[str] = set()
        canonical: list[str] = []
        for term in terms:
            if not isinstance(term, str):
                continue
            value = canonical_taste_term(term.strip())
            if value and value not in seen:
                seen.add(value)
                canonical.append(value)
        normalized[field] = canonical
    return normalized


def _normalize_profile_taste_features(profile: UserProfile) -> None:
    try:
        features = json.loads(profile.taste_features) if profile.taste_features else {}
    except (TypeError, ValueError):
        return
    if not isinstance(features, dict):
        return
    normalized = canonical_taste_features(features)
    if normalized != features:
        set_committed_value(profile, "taste_features", json.dumps(normalized))


async def _compare_and_swap(
    db: AsyncSession,
    profile: UserProfile,
    values: Mapping[str, object],
) -> UserProfile:
    expected_version = profile.profile_version
    next_version = (expected_version or 0) + 1
    result = await db.execute(
        update(UserProfile)
        .where(
            UserProfile.user_id == profile.user_id,
            UserProfile.profile_version == expected_version,
        )
        .values(**values, profile_version=next_version)
    )
    if result.rowcount != 1:
        raise ProfileConflictError(
            f"profile {profile.user_id!r} changed during update"
        )
    await db.refresh(profile)
    _normalize_profile_taste_features(profile)
    return profile


async def apply_update(
    db: AsyncSession,
    profile: UserProfile,
    values: Mapping[str, object],
    *,
    commit: bool = True,
) -> UserProfile:
    if not values:
        return profile
    values = {**values, **await translation_values(profile, values)}
    profile = await _compare_and_swap(db, profile, values)
    if commit:
        await db.commit()
        await db.refresh(profile)
    return profile


def diff_display_text(old: str, new: str) -> str:
    """Line-level diff for display_text edits. ADDED + REMOVED only."""
    old_lines = old.split("\n")
    new_lines = new.split("\n")
    diff = list(difflib.ndiff(old_lines, new_lines))
    added = [l[2:] for l in diff if l.startswith("+ ") and l[2:].strip()]
    removed = [l[2:] for l in diff if l.startswith("- ") and l[2:].strip()]
    parts = []
    if added:
        parts.append("ADDED:\n" + "\n".join(f'+ "{l}"' for l in added))
    if removed:
        parts.append("REMOVED:\n" + "\n".join(f'- "{l}"' for l in removed))
    return "\n\n".join(parts) if parts else _NO_CHANGES


async def get_profile(db: AsyncSession, user_id: str) -> UserProfile | None:
    result = await db.execute(
        select(UserProfile).where(UserProfile.user_id == user_id)
    )
    profile = result.scalar_one_or_none()
    if profile is not None:
        _normalize_profile_taste_features(profile)
    return profile


def serialize_profile(profile: UserProfile) -> dict:
    """The profile body every read route and the generation job's result carry."""
    try:
        taste_features = json.loads(profile.taste_features) if profile.taste_features else {}
    except ValueError:
        taste_features = {}
    return {
        "profile_text": profile.profile_text,
        "display_text": shown_display_text(profile),
        "taste_features": taste_features,
        "profile_version": profile.profile_version,
        "preferred_catalog": profile.preferred_catalog,
        "language": profile.language,
    }


def _warn_off_vocabulary(user_id: str, features: dict) -> None:
    """Warn when normalized profile vocabulary falls outside the controls."""
    for field, vocab in TASTE_VOCABS.items():
        terms = features.get(field)
        if not isinstance(terms, list):
            continue
        off_vocab = [t for t in terms if not isinstance(t, str) or t.casefold() not in vocab]
        if off_vocab:
            logger.warning(f"Off-vocabulary {field} saved for user {user_id}: {off_vocab}")


async def save_profile(
    db: AsyncSession,
    user_id: str,
    data: Mapping[str, object],
    *,
    language: str,
    preferred_catalog: str | None = None,
) -> UserProfile:
    """Insert or update the user's profile from an LLM-generated dict.
    Commit is the caller's, so paired writes can share one transaction."""
    profile = await get_profile(db, user_id)
    features = data.get("taste_features")
    if isinstance(features, dict):
        _warn_off_vocabulary(user_id, features)
    values = _accepted_values(data)
    values["language"] = language
    if preferred_catalog is not None:
        values["preferred_catalog"] = preferred_catalog
    if profile is None:
        profile = UserProfile(
            user_id=user_id,
            profile_text="",
            display_text="",
            taste_features="{}",
            profile_version=1,
        )
        values |= await translation_values(profile, values)
        for name, value in values.items():
            setattr(profile, name, value)
        db.add(profile)
        await db.flush()
        return profile
    return await apply_update(db, profile, values, commit=False)


def _preference_changes(
    profile: UserProfile, preferred_catalog: str | None, language: str | None
) -> dict[str, object]:
    """The playback catalog and language values that differ from the profile's."""
    wanted = {"preferred_catalog": preferred_catalog, "language": language}
    return {
        name: value
        for name, value in wanted.items()
        if value is not None and value != getattr(profile, name)
    }


async def update_preferences(
    db: AsyncSession,
    profile_id: int,
    outcome: ProfileEditOutcome | None = None,
    *,
    preferred_catalog: str | None = None,
    language: str | None = None,
) -> UserProfile | None:
    """Switch the playback catalog and/or language and nothing else. Commit is
    the caller's, so the edit route runs on one transaction whichever branch it takes."""
    profile = await db.get(UserProfile, profile_id)
    if profile is None:
        return None
    preferences = _preference_changes(profile, preferred_catalog, language)
    if not preferences:
        if outcome is not None:
            outcome.status = "unchanged"
        return profile
    if outcome is not None:
        # A preference flip is not a taste addition, so it leaves no applied edit.
        outcome.status = "updated"
    return await apply_update(db, profile, preferences, commit=False)


def diff_lines(raw: object) -> list[str]:
    """One string list, cleaned: strings only, stripped, blank-free,
    deduplicated in order; any other shape degrades to empty."""
    if not isinstance(raw, list):
        return []
    lines = (item.strip() for item in raw if isinstance(item, str))
    return list(dict.fromkeys(line for line in lines if line))


def stored_features(taste_features: str | None) -> dict:
    """A profile's taste_features column as a dict; anything else reads as empty."""
    try:
        features = json.loads(taste_features) if taste_features else {}
    except ValueError:
        return {}
    return features if isinstance(features, dict) else {}


def feature_lists(features: dict) -> dict[str, list[str]]:
    """The four lists a chat proposal may move terms in and out of."""
    return {name: diff_lines(features.get(name)) for name in TASTE_LISTS}


def _validated_moves(
    profile_id: int, name: str, raw: object, current: list[str]
) -> FeatureMoves:
    """One list's {add, remove} answer as the code can apply it: additions not
    already held, removals naming a held entry by its stored spelling, vocab terms only."""
    moves = raw if isinstance(raw, dict) else {}
    add, remove = diff_lines(moves.get("add")), diff_lines(moves.get("remove"))
    vocab = TASTE_VOCABS.get(name)
    if vocab is not None:
        add = [canonical_taste_term(term) for term in add]
        off_vocab = [term for term in add if term not in vocab]
        if off_vocab:
            logger.warning(
                "Feedback update for profile %s dropped off-vocabulary %s: %s",
                profile_id, name, off_vocab,
            )
        add = [term for term in add if term in vocab]
    held = {entry.casefold(): entry for entry in current}
    unknown = [term for term in remove if term.casefold() not in held]
    if unknown:
        # A removal that names nothing held would claim a change the user cannot see.
        logger.warning(
            "Feedback update for profile %s dropped %s removals naming nothing held: %s",
            profile_id, name, unknown,
        )
    removals = dict.fromkeys(held[term.casefold()] for term in remove if term.casefold() in held)
    additions: list[str] = []
    for term in add:
        if term.casefold() not in held:
            held[term.casefold()] = term
            additions.append(term)
    return FeatureMoves(add=tuple(additions), remove=tuple(removals))


def _feature_moves(
    profile_id: int, data: Mapping[str, object], lists: dict[str, list[str]]
) -> dict[str, FeatureMoves]:
    """The answer's list moves as the code can apply them; a missing or
    malformed features object moves nothing."""
    raw = data.get("features")
    raw = raw if isinstance(raw, dict) else {}
    return {
        name: _validated_moves(profile_id, name, raw.get(name), lists[name])
        for name in TASTE_LISTS
    }


def _moved_lists(features: dict, diff: ProfileDiff) -> dict[str, list[str]]:
    """The lists the diff moves, after its moves; untouched lists are left out."""
    lists = feature_lists(features)
    return {
        name: apply_moves(lists[name], diff.moves(name))
        for name in TASTE_LISTS
        if diff.moves(name).add or diff.moves(name).remove
    }


def _features_after(features: dict, diff: ProfileDiff) -> str | None:
    """taste_features with the diff's moves applied, None when no list moved. The
    hard gate reads the stored lists, so an accept cannot wait for the rewrite."""
    moved = _moved_lists(features, diff)
    if not moved:
        return None
    return json.dumps(canonical_taste_features({**features, **moved}))


def _require_json_object(data: object) -> dict:
    """Valid JSON that isn't an object (e.g. a bare list) is a failed attempt too."""
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object, got {type(data).__name__}")
    return data


async def _fallback_answer(
    messages: list[LLMMessage], stage: LLMStage, max_tokens: int, response_format: dict
) -> dict | None:
    """One attempt on the profile role's configured fallback provider, after the
    primary has spent both of its own."""
    try:
        llm = get_fallback_llm_for_role("profile")
        if llm is None:
            return None
        record_fallback("profile")
        stage.attempts += 1
        stage.fallback = True
        logger.warning("Profile LLM falling back to its secondary provider")
        return await llm.generate_json(
            messages, temperature=0.4, max_tokens=max_tokens, response_format=response_format
        )
    except Exception as e:
        logger.warning(f"Profile fallback provider failed: {e}")
        return None


async def _profile_answer(
    messages: list[LLMMessage],
    record: RequestRecord | None,
    max_tokens: int,
    response_format: dict,
) -> tuple[dict | None, bool]:
    """The profile role's JSON object answer and whether the fallback wrote it:
    two attempts on the primary, then one on the fallback. None means no
    provider answered."""
    data = None
    stage = llm_stage(record, "profile")
    for attempt in (1, 2):
        try:
            stage.attempts += 1
            llm = get_llm_for_role("profile")
            data = _require_json_object(await llm.generate_json(
                messages, temperature=0.4, max_tokens=max_tokens, response_format=response_format
            ))
            break
        except Exception as e:
            logger.warning(f"Profile LLM attempt {attempt} failed: {e}")
            if attempt == 1 and is_retryable(e):
                delay = retry_delay_seconds(e, default=_RETRY_BACKOFF_SECONDS)
                # None means the provider asked for longer than the hang-guard
                # cap, so skip the retry rather than sleep inside a request.
                if delay is not None:
                    stage.backoff_seconds += delay
                    await asyncio.sleep(delay)
                    continue
            # A refusal answers the same way next time.
            break
    if data is not None:
        return data, False
    data = await _fallback_answer(messages, stage, max_tokens, response_format)
    return (data, True) if isinstance(data, dict) else (None, False)


@dataclass(frozen=True)
class _TextEdit:
    """What a display_text edit lands: its column values, its line moves, the
    taste lists after the moves the LLM read from it, and the status it earns."""

    values: dict[str, str]
    lines: FeatureMoves
    lists: dict[str, list[str]]
    status: ProfileEditStatus


async def _text_edit(
    profile_id: int,
    profile: UserProfile,
    edited_display: str | None,
    lists: dict[str, list[str]],
    record: RequestRecord | None,
) -> _TextEdit:
    """The user's lines verbatim, with the LLM naming only the list moves they imply."""
    untouched = _TextEdit({}, FeatureMoves(), lists, "updated")
    if edited_display is None:
        return untouched
    edited = display_lines(edited_display)
    if edited == display_lines(shown_display_text(profile)):
        return untouched
    current = display_lines(profile.display_text)
    edited_english, values = await english_edit(profile, edited)
    lines = moves_between(current, edited_english)
    if not (lines.add or lines.remove):
        # Case, spacing or order alone: the lines land as written, no taste to extract.
        return _TextEdit(values, lines, lists, "updated")

    edit = ProfileDiff(added=lines.add, removed=lines.remove)
    change = "\n".join([_EDIT_CHANGE_HEADING, *edit.lines()])
    messages = build_profile_update_prompt_feedback("\n".join(current), lists, change)
    data, from_fallback = await _profile_answer(
        messages, record, _FEEDBACK_MAX_TOKENS, PROFILE_DIFF_RESPONSE_FORMAT
    )
    if data is None:
        # The lines are the user's own words; only the list moves needed a provider.
        logger.warning(
            "Edit update for profile %s lands its lines with no list moves", profile_id
        )
        return _TextEdit(values, lines, lists, "raw_fallback")
    served(record, "profile", by_fallback=from_fallback)
    moves = _feature_moves(profile_id, data, lists)
    after = {name: apply_moves(lists[name], moves[name]) for name in TASTE_LISTS}
    return _TextEdit(values, lines, after, "provider")


async def update_from_edit(
    db: AsyncSession,
    profile_id: int,
    edited_display: str | None,
    record: RequestRecord | None = None,
    *,
    preferred_catalog: str | None = None,
    language: str | None = None,
    lists: Mapping[str, Sequence[str]] | None = None,
    expected_version: int | None = None,
    outcome: ProfileEditOutcome | None = None,
) -> UserProfile | None:
    """Apply the user's display_text edit verbatim, then their explicit lists over
    whatever it implied. One diff, one write; commit is the caller's, which records it."""
    profile = await db.get(UserProfile, profile_id)
    if profile is None:
        return None
    if expected_version is not None and profile.profile_version != expected_version:
        raise ProfileConflictError(
            f"profile {profile_id!r} is past version {expected_version}"
        )

    features = stored_features(profile.taste_features)
    current = feature_lists(features)
    edit = await _text_edit(profile_id, profile, edited_display, current, record)
    effective = {**edit.lists, **{name: list(terms) for name, terms in (lists or {}).items()}}
    diff = ProfileDiff(
        added=edit.lines.add,
        removed=edit.lines.remove,
        **{name: moves_between(current[name], effective[name]) for name in TASTE_LISTS},
    )
    values: dict[str, object] = {
        **_preference_changes(profile, preferred_catalog, language),
        **edit.values,
    }
    taste_features = _features_after(features, diff)
    if taste_features is not None:
        values["taste_features"] = taste_features
    if not values:
        if outcome is not None:
            outcome.status = "unchanged"
        return profile

    read_version = profile.profile_version
    result = await apply_update(db, profile, values, commit=False)
    if outcome is not None:
        outcome.status = edit.status
        # A preference flip or a recased line adds no taste, so it leaves no applied edit.
        if diff.lines():
            outcome.applied = AppliedEdit(values=values, expected_version=read_version, diff=diff)
    return result


async def update_from_feedback(
    db: AsyncSession,
    profile_id: int,
    raw_message: str,
    record: RequestRecord | None = None,
) -> ProfileUpdate | None:
    """A durable taste statement as a display_text and taste-list update. None
    means no provider answered; a no-op means one did and found nothing to change."""
    # Scalar columns, not the ORM entity: preparation must not let profile
    # normalization or a deferred write change the caller's object.
    result = await db.execute(
        select(
            UserProfile.display_text,
            UserProfile.taste_features,
            UserProfile.profile_version,
        ).where(UserProfile.id == profile_id)
    )
    row = result.one_or_none()
    if row is None:
        return None
    display_text, taste_features, expected_version = row
    features = stored_features(taste_features)
    lists = feature_lists(features)
    messages = build_profile_update_prompt_feedback(display_text, lists, raw_message)
    data, from_fallback = await _profile_answer(
        messages, record, _FEEDBACK_MAX_TOKENS, PROFILE_DIFF_RESPONSE_FORMAT
    )
    if data is None:
        return None
    served(record, "profile", by_fallback=from_fallback)

    current = display_lines(display_text)
    moves = _feature_moves(profile_id, data, lists)
    added = drop_artist_list_lines(
        [strip_emphasis(line) for line in diff_lines(data.get("added"))],
        [*lists["artists_core"], *moves["artists_core"].add],
    )
    lines = _validated_moves(
        profile_id,
        "display_text",
        {"add": added, "remove": data.get("removed")},
        current,
    )
    diff = ProfileDiff(added=lines.add, removed=lines.remove, **moves)

    values: list[tuple[str, str]] = []
    if diff.added or diff.removed:
        values.append(("display_text", "\n".join(apply_moves(current, lines))))
    taste_features = _features_after(features, diff)
    if taste_features is not None:
        values.append(("taste_features", taste_features))
    # Building this proposal stays pure; the caller decides whether and when to apply it.
    return ProfileUpdate(expected_version=expected_version, values=tuple(values), diff=diff)


def _held_moves(moves: FeatureMoves, current: Sequence[str]) -> FeatureMoves:
    """The moves the current list still shows: additions still held, removals still absent."""
    held = {term.casefold() for term in current}
    return FeatureMoves(
        add=tuple(term for term in moves.add if term.casefold() in held),
        remove=tuple(term for term in moves.remove if term.casefold() not in held),
    )


def _still_in_effect(
    diff: ProfileDiff, lines: list[str], lists: dict[str, list[str]]
) -> ProfileDiff:
    """The part of a hand edit that no later change has undone."""
    shown = _held_moves(FeatureMoves(add=diff.added, remove=diff.removed), lines)
    return ProfileDiff(
        added=shown.add,
        removed=shown.remove,
        **{name: _held_moves(diff.moves(name), lists[name]) for name in TASTE_LISTS},
    )


async def rewrite_profile(
    db: AsyncSession,
    profile_id: int,
    anchor: datetime | None,
    accepted_changes: list[AcceptedChange],
    liked: list[str],
    disliked: list[str],
    record: RequestRecord | None = None,
) -> ProfileUpdate | None:
    """Full profile rewrite from the changes accepted and the tracks rated since
    `anchor`, the last one. None means no rewrite landed and the profile is untouched."""
    # Scalar read, as in update_from_feedback.
    result = await db.execute(
        select(
            UserProfile.profile_text,
            UserProfile.display_text,
            UserProfile.taste_features,
            UserProfile.profile_version,
        ).where(UserProfile.id == profile_id)
    )
    row = result.one_or_none()
    if row is None:
        return None
    profile_text, display_text, taste_features, expected_version = row

    current_features = canonical_taste_features(stored_features(taste_features))
    held_lines, held_lists = display_lines(display_text), feature_lists(current_features)
    # Hand edits count for as long as the current profile still shows them.
    earlier = (
        await accepted_changes_since(db, profile_id, None, kinds=("edit",), until=anchor)
        if anchor is not None
        else []
    )
    earlier_edits = [_still_in_effect(edit.diff, held_lines, held_lists) for edit in earlier]
    window_edits = [
        _still_in_effect(change.diff, held_lines, held_lists)
        for change in accepted_changes
        if change.kind == "edit"
    ]
    # The new brief is written fresh from the profile; the old one would only anchor it.
    current_features.pop("recommendation_brief", None)
    messages = build_profile_rewrite_prompt(
        profile_text,
        current_features,
        accepted_changes,
        liked,
        disliked,
        display_text=display_text,
    )
    data, from_fallback = await _profile_answer(
        messages, record, _REWRITE_MAX_TOKENS, PROFILE_RESPONSE_FORMAT
    )
    if data is None:
        return None

    raw_profile_text = data.get("profile_text")
    new_profile_text = raw_profile_text.strip() if isinstance(raw_profile_text, str) else ""
    if not new_profile_text:
        # An empty profile_text is not a successful rewrite: it would bump
        # profile_version and claim a profile that says nothing.
        return None
    raw_display_text = data.get("display_text")
    new_display_text = raw_display_text.strip() if isinstance(raw_display_text, str) else ""
    new_features = data.get("taste_features")

    served(record, "profile", by_fallback=from_fallback)

    # A hand edit is the user's explicit choice; the rewrite may not undo it, so every
    # edit's lines and list moves still in effect are re-applied to the answer.
    values: dict[str, object] = {"profile_text": new_profile_text}
    edits = [*earlier_edits, *window_edits]
    if new_display_text:
        lines = drop_artist_list_lines(
            display_lines(strip_emphasis(new_display_text)), _artists_core(new_features)
        )
        for edit in edits:
            lines = apply_moves(lines, FeatureMoves(add=edit.added, remove=edit.removed))
        values["display_text"] = "\n".join(lines)
    if isinstance(new_features, dict):
        for edit in edits:
            new_features = {**new_features, **_moved_lists(new_features, edit)}
        # Avoid holds only stated rejections, and every stated move already landed in it.
        new_features = {**new_features, "avoid": held_lists["avoid"]}
        values["taste_features"] = json.dumps(canonical_taste_features(new_features))

    # The caller applies this proposal; preparation writes nothing.
    return ProfileUpdate(
        expected_version=expected_version,
        values=tuple(values.items()),
    )
