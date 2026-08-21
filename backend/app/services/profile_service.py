import difflib
import json
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.prompts.profile_prompt import (
    build_profile_update_prompt_edit,
    build_profile_update_prompt_feedback,
)
from app.llm.base import LLMMessage
from app.llm.fallback_telemetry import record_fallback
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.models.profile import UserProfile
from app.services.request_telemetry import RequestRecord, persisting

logger = logging.getLogger(__name__)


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
    return "\n\n".join(parts) if parts else "No changes detected."


async def get_profile(db: AsyncSession, session_id: str) -> UserProfile | None:
    result = await db.execute(
        select(UserProfile).where(UserProfile.session_id == session_id)
    )
    return result.scalar_one_or_none()


async def save_profile(
    db: AsyncSession,
    session_id: str,
    data: dict,
) -> UserProfile:
    """Insert or update profile for the session from an LLM-generated dict."""
    profile = await get_profile(db, session_id)
    features = data.get("taste_features", {})
    if profile is None:
        profile = UserProfile(session_id=session_id)
        db.add(profile)
    profile.profile_text = data.get("profile_text", "")
    profile.display_text = data.get("display_text", "")
    profile.taste_features = (
        json.dumps(features) if isinstance(features, dict) else (features or "{}")
    )
    profile.profile_version = (profile.profile_version or 0) + 1
    await db.commit()
    await db.refresh(profile)
    return profile


async def update_from_edit(
    db: AsyncSession,
    session_id: str,
    edited_display: str,
) -> UserProfile | None:
    """User edited display_text. Diff with old, ask LLM to reconcile profile_text + features.

    LLM regenerates display_text fresh from updated profile_text.
    Sonora doesn't consume it.
    """
    profile = await get_profile(db, session_id)
    if profile is None:
        return None

    old_display = profile.display_text or ""
    edit_diff = _diff_display_text(old_display, edited_display)

    try:
        features_dict = json.loads(profile.taste_features) if profile.taste_features else {}
    except ValueError:
        features_dict = {}

    messages = build_profile_update_prompt_edit(
        profile.profile_text,
        features_dict,
        edit_diff,
    )

    try:
        # Provider acquisition is inside the guard: a misconfigured or
        # keyless role raises (ValueError from get_llm_for_role), caught by
        # the except below, which falls back to saving the user's raw edit.
        data = await get_llm_for_role("profile").generate_json(messages, temperature=0.4)
    except Exception as e:
        logger.warning(f"Update LLM failed: {e}")
        # Fallback: keep the user's edit, leave profile_text + features unchanged.
        profile.display_text = edited_display
        await db.commit()
        await db.refresh(profile)
        return profile

    raw_profile_text = data.get("profile_text")
    new_profile_text = raw_profile_text.strip() if isinstance(raw_profile_text, str) else ""
    new_display_text = (data.get("display_text") or "").strip()
    new_features = data.get("taste_features")

    if new_profile_text:
        profile.profile_text = new_profile_text
    if new_display_text:
        profile.display_text = new_display_text  # LLM-regenerated, not the user's raw edit
    else:
        profile.display_text = edited_display
    if isinstance(new_features, dict):
        profile.taste_features = json.dumps(new_features)

    profile.profile_version = (profile.profile_version or 0) + 1
    await db.commit()
    await db.refresh(profile)
    return profile


async def _fallback_rewrite(messages: list[LLMMessage]) -> dict | None:
    """One attempt on the profile role's configured fallback provider
    (OWNER-13), after the primary has spent both of its own. None means no
    fallback is configured — the shipped default — or that it failed too;
    either way the caller degrades exactly as it did before the mechanism.

    No outage/refusal split, unlike the three pipeline stages: this role's
    retry loop is deliberately blind, so there is no classification to license
    the attempt from, and inventing one would skip the fallback on precisely
    the failures another provider is most likely to survive.
    """
    try:
        # Acquisition inside the guard, as at every other fallback site: a
        # fallback naming a keyless provider fails like the outage it stands in
        # for.
        llm = get_fallback_llm_for_role("profile")
        if llm is None:
            return None
        record_fallback("profile")
        logger.warning("Profile rewrite falling back to its secondary provider")
        return await llm.generate_json(messages, temperature=0.4)
    except Exception as e:
        logger.warning(f"Profile fallback provider failed: {e}")
        return None


async def update_from_feedback(
    db: AsyncSession,
    session_id: str,
    feedback_summary: str,
    raw_message: str,
    record: RequestRecord | None = None,
) -> UserProfile | None:
    """Conversational profile update (spec §3.2): the planner routed a durable
    taste statement here. Returns None on missing profile, or on LLM failure
    after one retry and the role's optional fallback provider (OWNER-13) —
    profile untouched either way; the caller emits the apology.

    `record` is the §15 request record when the caller keeps one; under
    no_persist the rewrite is still computed and timed but never committed.
    """
    profile = await get_profile(db, session_id)
    if profile is None:
        return None

    try:
        features_dict = json.loads(profile.taste_features) if profile.taste_features else {}
    except ValueError:
        features_dict = {}
    messages = build_profile_update_prompt_feedback(
        profile.profile_text,
        features_dict,
        feedback_summary,
        raw_message,
    )

    data = None
    for attempt in (1, 2):
        try:
            # Provider acquisition is inside the guard: a misconfigured or
            # keyless role raises (ValueError from get_llm_for_role), caught
            # by the except below; if both attempts fail, data stays None and
            # the role's fallback provider gets the last word.
            data = await get_llm_for_role("profile").generate_json(messages, temperature=0.4)
            break
        except Exception as e:
            logger.warning(f"Feedback update LLM attempt {attempt} failed: {e}")
    if data is None:
        data = await _fallback_rewrite(messages)
    if not isinstance(data, dict):
        return None

    raw_profile_text = data.get("profile_text")
    new_profile_text = raw_profile_text.strip() if isinstance(raw_profile_text, str) else ""
    if not new_profile_text:
        # An empty/no-op profile_text is not a successful update (spec
        # §3.2) — without this guard an empty-dict-ish LLM response would
        # still bump profile_version and claim "Atualizei seu perfil" with
        # zero actual changes. Also covers a non-str profile_text (e.g. the
        # LLM returning a list/int), which the isinstance gate above treats
        # as missing.
        return None
    new_display_text = (data.get("display_text") or "").strip()
    new_features = data.get("taste_features")

    # new_profile_text is guaranteed truthy here (early return above), so
    # the assignment is unconditional — no redundant `if new_profile_text:`.
    profile.profile_text = new_profile_text
    if new_display_text:
        profile.display_text = new_display_text
    if isinstance(new_features, dict):
        profile.taste_features = json.dumps(new_features)

    profile.profile_version = (profile.profile_version or 0) + 1
    # §15 no_persist: the profile is the state a campaign measures against, so a
    # run that rewrote it would change the input of every prompt after this one.
    # The mutated object is left in the session and dies with it — nothing else
    # on the request path commits under the switch either.
    if persisting(record):
        await db.commit()
        await db.refresh(profile)
    return profile
