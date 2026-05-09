import difflib
import json
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm import get_llm_provider
from app.llm.prompts.profile_prompt import build_profile_update_prompt_edit
from app.models.profile import UserProfile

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
    sig = data.get("taste_signature", {})
    features = data.get("taste_features", {})
    if profile is None:
        profile = UserProfile(session_id=session_id)
        db.add(profile)
    profile.profile_text = data.get("profile_text", "")
    profile.display_text = data.get("display_text", "")
    profile.taste_signature = json.dumps(sig) if isinstance(sig, dict) else (sig or "{}")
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
    """User edited display_text. Diff with old, ask LLM to reconcile profile_text + signature.

    Per design: LLM regenerates display_text fresh from updated profile_text. The user's
    edit is treated as input signal, not as final state. taste_features is left stale —
    Sonora doesn't consume it.
    """
    profile = await get_profile(db, session_id)
    if profile is None:
        return None

    old_display = profile.display_text or ""
    edit_diff = _diff_display_text(old_display, edited_display)

    sig_dict = json.loads(profile.taste_signature) if profile.taste_signature else {}

    messages = build_profile_update_prompt_edit(
        profile.profile_text,
        sig_dict,
        edit_diff,
    )

    llm = get_llm_provider(phase="profile")
    try:
        data = await llm.generate_json(messages, temperature=0.4)
    except Exception as e:
        logger.warning(f"Update LLM failed: {e}")
        # Fallback: keep the user's edit, leave profile_text + signature unchanged.
        profile.display_text = edited_display
        await db.commit()
        await db.refresh(profile)
        return profile

    new_profile_text = (data.get("profile_text") or "").strip()
    new_display_text = (data.get("display_text") or "").strip()
    new_signature = data.get("taste_signature")

    if new_profile_text:
        profile.profile_text = new_profile_text
    if new_display_text:
        profile.display_text = new_display_text  # LLM-regenerated, not the user's raw edit
    else:
        profile.display_text = edited_display
    if isinstance(new_signature, dict):
        profile.taste_signature = json.dumps(new_signature)

    profile.profile_version = (profile.profile_version or 0) + 1
    await db.commit()
    await db.refresh(profile)
    return profile
