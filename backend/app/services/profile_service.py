import asyncio
import difflib
import json
import logging
from dataclasses import dataclass
from typing import Literal, Mapping

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.llm.prompts.profile_prompt import (
    build_profile_rewrite_prompt,
    build_profile_update_prompt_edit,
    build_profile_update_prompt_feedback,
)
from app.llm.prompts.taste_vocab import (
    ALL_GENRES,
    ALL_INSTRUMENTS,
    canonical_taste_term,
)
from app.llm.base import LLMMessage, is_retryable, retry_delay_seconds
from app.llm.fallback_telemetry import record_fallback
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.models.profile import UserProfile
from app.services.request_telemetry import (
    LLMStage,
    RequestRecord,
    llm_stage,
    persisting,
    served,
)

logger = logging.getLogger(__name__)

# Flat wait before the one retry when the provider names no Retry-After.
_RETRY_BACKOFF_SECONDS = 0.2

# The empty diff: every changed line was blank/whitespace-only.
_NO_CHANGES = "No changes detected."

# A chat proposal is a few summary lines, so it gets a short leash.
_FEEDBACK_MAX_TOKENS = 512
# A full rewrite emits every field from scratch, so it needs more room.
_REWRITE_MAX_TOKENS = 4096

# Controlled vocabularies the profile prompts bind genres/instruments to,
# casefolded for the save-time drift warning.
_GENRES_VOCAB = frozenset(g.casefold() for g in ALL_GENRES)
_INSTRUMENTS_VOCAB = frozenset(i.casefold() for i in ALL_INSTRUMENTS)

ProfileEditStatus = Literal["provider", "raw_fallback", "updated", "unchanged"]


@dataclass(frozen=True)
class AppliedEdit:
    """A display_text edit that landed, for the caller to record. `summary` is the
    diff the edit prompt was handed, so it is never the empty-diff placeholder."""

    values: dict[str, object]
    expected_version: int
    summary: str


@dataclass
class ProfileEditOutcome:
    status: ProfileEditStatus | None = None
    # Set only when a display_text edit was actually written; None for unchanged
    # edits, preference-only flips, and no-persist requests.
    applied: AppliedEdit | None = None

    @property
    def degraded(self) -> bool:
        return self.status == "raw_fallback"


@dataclass(frozen=True)
class ProfileUpdate:
    """A sparse profile rewrite, held as a proposal until the caller applies it.
    added/removed are the display_text lines a chat proposal changes;
    avoid_genres are the rejections it appends to taste_features["avoid"]."""

    expected_version: int
    values: tuple[tuple[str, str], ...]
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    avoid_genres: tuple[str, ...] = ()

    @property
    def is_noop(self) -> bool:
        """The LLM answered and found nothing durable to change."""
        return not self.values


class ProfileConflictError(Exception):
    """A profile changed after this update read its version."""


def _accepted_values(data: Mapping[str, object]) -> dict[str, object]:
    values: dict[str, object] = {}
    profile_text = data.get("profile_text")
    if isinstance(profile_text, str) and profile_text.strip():
        values["profile_text"] = profile_text
    display_text = data.get("display_text")
    if isinstance(display_text, str) and display_text.strip():
        values["display_text"] = display_text
    features = data.get("taste_features")
    if isinstance(features, dict):
        values["taste_features"] = json.dumps(_canonical_taste_features(features))
    return values


def _canonical_taste_features(features: dict) -> dict:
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
    normalized = _canonical_taste_features(features)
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
            UserProfile.session_id == profile.session_id,
            UserProfile.profile_version == expected_version,
        )
        .values(**values, profile_version=next_version)
    )
    if result.rowcount != 1:
        raise ProfileConflictError(
            f"profile {profile.session_id!r} changed during update"
        )
    await db.refresh(profile)
    _normalize_profile_taste_features(profile)
    return profile


async def _apply_update(
    db: AsyncSession,
    profile: UserProfile,
    values: Mapping[str, object],
    record: RequestRecord | None,
    *,
    commit: bool = True,
) -> UserProfile:
    if not values:
        return profile
    if not persisting(record):
        return profile
    profile = await _compare_and_swap(db, profile, values)
    if commit:
        await db.commit()
        await db.refresh(profile)
    return profile


def _diff_display_text(old: str, new: str) -> str:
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


async def get_profile(db: AsyncSession, session_id: str) -> UserProfile | None:
    result = await db.execute(
        select(UserProfile).where(UserProfile.session_id == session_id)
    )
    profile = result.scalar_one_or_none()
    if profile is not None:
        _normalize_profile_taste_features(profile)
    return profile


def _warn_off_vocabulary(session_id: str, features: dict) -> None:
    """Warn when normalized profile vocabulary falls outside the controls."""
    for field, vocab in (("genres", _GENRES_VOCAB), ("instruments", _INSTRUMENTS_VOCAB)):
        terms = features.get(field)
        if not isinstance(terms, list):
            continue
        off_vocab = [t for t in terms if not isinstance(t, str) or t.casefold() not in vocab]
        if off_vocab:
            logger.warning(f"Off-vocabulary {field} saved for session {session_id}: {off_vocab}")


async def save_profile(
    db: AsyncSession,
    session_id: str,
    data: Mapping[str, object],
    *,
    language: str,
    preferred_catalog: str | None = None,
) -> UserProfile:
    """Insert or update the session's profile from an LLM-generated dict.
    Commit is the caller's, so paired writes can share one transaction."""
    profile = await get_profile(db, session_id)
    features = data.get("taste_features")
    if isinstance(features, dict):
        _warn_off_vocabulary(session_id, features)
    values = _accepted_values(data)
    values["language"] = language
    if preferred_catalog is not None:
        values["preferred_catalog"] = preferred_catalog
    if profile is None:
        profile = UserProfile(
            session_id=session_id,
            profile_text="",
            display_text="",
            taste_features="{}",
            profile_version=1,
        )
        for name, value in values.items():
            setattr(profile, name, value)
        db.add(profile)
        return profile
    return await _apply_update(db, profile, values, None, commit=False)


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


async def update_from_edit(
    db: AsyncSession,
    session_id: str,
    edited_display: str,
    record: RequestRecord | None = None,
    *,
    preferred_catalog: str | None = None,
    language: str | None = None,
    outcome: ProfileEditOutcome | None = None,
) -> UserProfile | None:
    """Reconcile profile_text and features against the user's display_text edit,
    with the LLM regenerating display_text from the updated profile_text.
    Commit is the caller's, so it can record the edit in the same transaction."""
    profile = await get_profile(db, session_id)
    if profile is None:
        return None

    old_display = profile.display_text or ""
    edit_diff = _diff_display_text(old_display, edited_display)
    preferences = _preference_changes(profile, preferred_catalog, language)
    if edit_diff == _NO_CHANGES:
        # Whitespace-only edits diff to nothing, so the rewrite would only
        # overwrite display_text and bump profile_version for zero change.
        if not preferences:
            if outcome is not None:
                outcome.status = "unchanged"
            return profile
        if outcome is not None:
            # A preference flip is not a taste addition, so it leaves no applied edit.
            outcome.status = "updated"
        return await _apply_update(db, profile, preferences, record, commit=False)

    try:
        features_dict = json.loads(profile.taste_features) if profile.taste_features else {}
    except ValueError:
        features_dict = {}

    messages = build_profile_update_prompt_edit(
        profile.profile_text,
        features_dict,
        edit_diff,
        language or profile.language,
    )

    try:
        llm = get_llm_for_role("profile")
        data = await llm.generate_json(messages, temperature=0.4)
    except Exception as e:
        logger.warning(f"Update LLM failed: {e}")
        # Keep the user's edit, leave profile_text and features unchanged.
        values: dict[str, object] = {"display_text": edited_display, **preferences}
        expected_version = profile.profile_version
        result = await _apply_update(db, profile, values, record, commit=False)
        if outcome is not None:
            outcome.status = "raw_fallback"
            if persisting(record):
                outcome.applied = AppliedEdit(
                    values=values,
                    expected_version=expected_version,
                    summary=edit_diff,
                )
        return result

    raw_profile_text = data.get("profile_text")
    new_profile_text = raw_profile_text.strip() if isinstance(raw_profile_text, str) else ""
    raw_display_text = data.get("display_text")
    new_display_text = raw_display_text.strip() if isinstance(raw_display_text, str) else ""
    new_features = data.get("taste_features")

    values: dict[str, object] = {}
    if new_profile_text:
        values["profile_text"] = new_profile_text
    if new_display_text:
        values["display_text"] = new_display_text  # LLM-regenerated, not the user's raw edit
    else:
        values["display_text"] = edited_display
    if isinstance(new_features, dict):
        values["taste_features"] = json.dumps(_canonical_taste_features(new_features))
    values.update(preferences)

    expected_version = profile.profile_version
    result = await _apply_update(db, profile, values, record, commit=False)
    if outcome is not None:
        outcome.status = "provider"
        if persisting(record):
            outcome.applied = AppliedEdit(
                values=values,
                expected_version=expected_version,
                summary=edit_diff,
            )
    return result


async def update_preferences(
    db: AsyncSession,
    session_id: str,
    record: RequestRecord | None = None,
    outcome: ProfileEditOutcome | None = None,
    *,
    preferred_catalog: str | None = None,
    language: str | None = None,
) -> UserProfile | None:
    """Switch the playback catalog and/or language and nothing else. Commit is
    the caller's, so the edit route runs on one transaction whichever branch it takes."""
    profile = await get_profile(db, session_id)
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
    return await _apply_update(db, profile, preferences, record, commit=False)


def _diff_lines(raw: object) -> list[str]:
    """One string list, cleaned: strings only, stripped, blank-free,
    deduplicated in order; any other shape degrades to empty."""
    if not isinstance(raw, list):
        return []
    lines = (item.strip() for item in raw if isinstance(item, str))
    return list(dict.fromkeys(line for line in lines if line))


def _stored_features(taste_features: str | None) -> dict:
    """A profile's taste_features column as a dict; anything else reads as empty."""
    try:
        features = json.loads(taste_features) if taste_features else {}
    except ValueError:
        return {}
    return features if isinstance(features, dict) else {}


def _new_avoid_genres(raw: object, current_avoid: list[str]) -> list[str]:
    """The answer's rejected genres, minus the ones the profile already avoids."""
    known = {term.lower() for term in current_avoid}
    genres = (line.lower() for line in _diff_lines(raw))
    return list(dict.fromkeys(genre for genre in genres if genre not in known))


def _require_json_object(data: object) -> dict:
    """Valid JSON that isn't an object (e.g. a bare list) is a failed attempt too."""
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object, got {type(data).__name__}")
    return data


async def _fallback_rewrite(
    messages: list[LLMMessage], stage: LLMStage, max_tokens: int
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
        logger.warning("Profile rewrite falling back to its secondary provider")
        return await llm.generate_json(messages, temperature=0.4, max_tokens=max_tokens)
    except Exception as e:
        logger.warning(f"Profile fallback provider failed: {e}")
        return None


async def update_from_feedback(
    db: AsyncSession,
    session_id: str,
    raw_message: str,
    record: RequestRecord | None = None,
) -> ProfileUpdate | None:
    """Conversational profile update: the planner routed a durable taste
    statement here. Touches display_text and the avoid list. None means no
    provider answered; a no-op update means one did and found nothing to change."""
    # Scalar columns, not the ORM entity: preparation must not let profile
    # normalization or a deferred write change the caller's object.
    result = await db.execute(
        select(
            UserProfile.display_text,
            UserProfile.taste_features,
            UserProfile.profile_version,
            UserProfile.language,
        ).where(UserProfile.session_id == session_id)
    )
    row = result.one_or_none()
    if row is None:
        return None
    display_text, taste_features, expected_version, language = row
    messages = build_profile_update_prompt_feedback(display_text, raw_message, language)

    data = None
    from_fallback = False
    stage = llm_stage(record, "profile")
    for attempt in (1, 2):
        try:
            stage.attempts += 1
            llm = get_llm_for_role("profile")
            data = _require_json_object(await llm.generate_json(
                messages, temperature=0.4, max_tokens=_FEEDBACK_MAX_TOKENS
            ))
            break
        except Exception as e:
            logger.warning(f"Feedback update LLM attempt {attempt} failed: {e}")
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
    if data is None:
        data = await _fallback_rewrite(messages, stage, _FEEDBACK_MAX_TOKENS)
        from_fallback = data is not None
    if not isinstance(data, dict):
        return None
    served(record, "profile", by_fallback=from_fallback)

    current = list(dict.fromkeys(line for line in (l.strip() for l in display_text.splitlines()) if line))
    added = [line for line in _diff_lines(data.get("added")) if line not in current]
    # A removal that names no shown line would claim a change the user cannot see.
    named = _diff_lines(data.get("removed"))
    removed = [line for line in named if line in current]
    if len(removed) < len(named):
        logger.warning(
            "Feedback update for session %s dropped removals naming no shown line: %s",
            session_id, [line for line in named if line not in current],
        )
    features = _stored_features(taste_features)
    current_avoid = _diff_lines(features.get("avoid"))
    avoid_genres = _new_avoid_genres(data.get("avoid_genres"), current_avoid)

    values: list[tuple[str, str]] = []
    if added or removed:
        kept = [line for line in current if line not in removed]
        values.append(("display_text", "\n".join(kept + added)))
    if avoid_genres:
        # Written here rather than left to the periodic rewrite, so the hard gate
        # enforces the rejection from the next turn on.
        values.append((
            "taste_features",
            json.dumps(
                _canonical_taste_features({**features, "avoid": current_avoid + avoid_genres})
            ),
        ))
    # Building this proposal stays pure for normal and no_persist requests alike;
    # the caller decides whether and when to apply it.
    return ProfileUpdate(
        expected_version=expected_version,
        values=tuple(values),
        added=tuple(added),
        removed=tuple(removed),
        avoid_genres=tuple(avoid_genres),
    )


async def rewrite_profile(
    db: AsyncSession,
    session_id: str,
    accepted_changes: list[str],
    liked: list[str],
    disliked: list[str],
    record: RequestRecord | None = None,
) -> ProfileUpdate | None:
    """Full profile rewrite from the changes accepted and the tracks rated since
    the last one. None means no rewrite landed and the profile is untouched."""
    # Scalar columns, not the ORM entity: preparation must not let profile
    # normalization or a deferred write change the caller's object.
    result = await db.execute(
        select(
            UserProfile.profile_text,
            UserProfile.taste_features,
            UserProfile.profile_version,
            UserProfile.language,
        ).where(UserProfile.session_id == session_id)
    )
    row = result.one_or_none()
    if row is None:
        return None
    profile_text, taste_features, expected_version, language = row

    messages = build_profile_rewrite_prompt(
        profile_text,
        _canonical_taste_features(_stored_features(taste_features)),
        accepted_changes,
        liked,
        disliked,
        language,
    )

    data = None
    from_fallback = False
    stage = llm_stage(record, "profile")
    for attempt in (1, 2):
        try:
            stage.attempts += 1
            llm = get_llm_for_role("profile")
            data = _require_json_object(await llm.generate_json(
                messages, temperature=0.4, max_tokens=_REWRITE_MAX_TOKENS
            ))
            break
        except Exception as e:
            logger.warning(f"Profile rewrite LLM attempt {attempt} failed: {e}")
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
    if data is None:
        data = await _fallback_rewrite(messages, stage, _REWRITE_MAX_TOKENS)
        from_fallback = data is not None
    if not isinstance(data, dict):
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

    values: dict[str, object] = {"profile_text": new_profile_text}
    if new_display_text:
        values["display_text"] = new_display_text
    if isinstance(new_features, dict):
        values["taste_features"] = json.dumps(_canonical_taste_features(new_features))

    # The caller applies this proposal; preparation writes nothing.
    return ProfileUpdate(
        expected_version=expected_version,
        values=tuple(values.items()),
    )
