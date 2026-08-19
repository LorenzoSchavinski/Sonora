"""End-to-end v2 pipeline test harness. Dev/diagnostic tool, not part of the app.

Run from the repo root:
    uv run python backend/scripts/e2e_recommend_test.py [--profile N] [--keep]

Interactively pick a stored profile (or pass --profile N to skip the prompt),
then runs a fixed battery of test messages through the REAL v2 pipeline —
the same orchestration api/recommendations.py uses: planner -> constraint
builder -> proposer -> catalog verification -> seen filter -> enrichment ->
gates -> ranker -> responder -> output validation -> persistence — printing
the planner's flags, the §15 funnel counts, and the final picks per prompt.

Proposer/profile/responder are forced onto Groq (gpt-oss-120b) regardless of
.env, so this never depends on or burns Gemini's free-tier quota. Planner is
already Groq per the locked role assignment (v2_spec.md §14).

Persistence is real: the pipeline commits messages and recommendations as it
runs (recommendation_service._finish_v2 commits internally — there is no
clean way to run the real path without that). By default this script deletes
everything it created for the chosen session once the battery finishes, so
your blocklist and conversation history return to their pre-run state. Pass
--keep to leave the test run's writes in place (e.g. to see decay/blocklist
behavior for real).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Windows consoles default to a legacy codepage (e.g. cp932) that can't
# encode most track titles/artists or the § section markers below.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

# Force test-mode LLM roles before the first app.config import, so this is
# self-contained regardless of what .env currently has, and never spends
# Gemini's free-tier quota. Planner stays on its locked assignment (Groq).
os.environ.setdefault("PROPOSER_PROVIDER", "groq")
os.environ.setdefault("PROPOSER_MODEL", "openai/gpt-oss-120b")
os.environ.setdefault("RESPONDER_PROVIDER", "groq")
os.environ.setdefault("RESPONDER_MODEL", "openai/gpt-oss-120b")
os.environ.setdefault("PROFILE_PROVIDER", "groq")
os.environ.setdefault("PROFILE_MODEL", "openai/gpt-oss-120b")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.logging_config import configure_logging  # noqa: E402
from app.models.conversation import Conversation, Message  # noqa: E402
from app.models.profile import UserProfile  # noqa: E402
from app.models.recommendation import Recommendation  # noqa: E402
from app.services import planner, recommendation_service  # noqa: E402
from app.services.constraints import ConflictOverride, build_constraints  # noqa: E402
from app.services.memory_service import MemoryService  # noqa: E402
from app.services.planner import PlanFlags  # noqa: E402

_PROMPT_DELAY_S = 1.0  # courtesy pause between prompts — provider rate limits

_FUNNEL_ORDER = [
    "proposed", "strict_resolved", "ambiguous", "hallucinated",
    "dropped_no_preview", "dropped_invalid_source_id", "search_error",
    "post_seen_filter", "post_gates", "ranked",
    "validation_backfill", "delivered",
    "responder_fallback", "topup_skipped_disabled",
    "novelty_overlap_warning", "unverified_claim_warning",
]


def _active_flag_names(flags: PlanFlags) -> list[str]:
    names = []
    if flags.similar_to_artists:
        names.append(f"similar_to_artists={flags.similar_to_artists}")
    if flags.similar_to_songs:
        names.append(f"similar_to_songs={flags.similar_to_songs}")
    if flags.more_by_artist:
        names.append(f"more_by_artist={flags.more_by_artist!r}")
    if flags.exclude_artists:
        names.append(f"exclude_artists={flags.exclude_artists}")
    if flags.exclude_genres:
        names.append(f"exclude_genres={flags.exclude_genres}")
    if flags.genres_wanted.values:
        names.append(f"genres_wanted={flags.genres_wanted.values} exclusive={flags.genres_wanted.exclusive}")
    if flags.countries.values:
        names.append(f"countries={flags.countries.values} exclusive={flags.countries.exclusive}")
    if flags.wants_novelty:
        names.append("wants_novelty")
    if flags.wants_fresh:
        names.append("wants_fresh")
    return names or ["(none)"]


def _snippet(text: str | None, n: int = 200) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text[:n] + ("..." if len(text) > n else "")


async def _load_profiles(db: AsyncSession) -> list[UserProfile]:
    result = await db.execute(select(UserProfile))
    return list(result.scalars().all())


def _choose_profile_index(profiles: list[UserProfile], preselected: int | None) -> int:
    print(f"\nStored profiles ({len(profiles)}):\n")
    for i, p in enumerate(profiles, start=1):
        print(f"[{i}] session={p.session_id}")
        print(f"    {_snippet(p.display_text or p.profile_text)}\n")
    if preselected is not None:
        return preselected - 1
    while True:
        choice = input(f"Pick a profile [1-{len(profiles)}]: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(profiles):
            return int(choice) - 1
        print("Invalid choice.")


def _build_test_prompts(profile: UserProfile) -> list[tuple[str, str]]:
    try:
        features = json.loads(profile.taste_features or "{}")
    except ValueError:
        features = {}
    artists = features.get("artists_core") or []
    genres = features.get("genres") or []
    artist = artists[0] if artists else "an artist you know"
    genre = genres[0] if genres else "a genre you like"
    return [
        ("baseline, no explicit flags (§5.10 profile-only)",
         "recommend me something based on my profile"),
        ("similar_to_artists",
         f"something similar to {artist}"),
        ("more_by_artist (§5.3 focus branch)",
         f"more by {artist}"),
        ("wants_novelty (§5.8)",
         "surprise me, something outside my usual taste"),
        ("genres_wanted exclusive (§5.6)",
         f"only {genre}, nothing else"),
    ]


def _print_funnel(counts: dict) -> None:
    parts = [f"{k}={counts[k]}" for k in _FUNNEL_ORDER if k in counts]
    extra = [f"{k}={v}" for k, v in counts.items() if k not in _FUNNEL_ORDER]
    print("  funnel: " + " ".join(parts + extra) if (parts or extra) else "  funnel: (empty)")


async def _run_prompt(
    db: AsyncSession, profile: UserProfile, session_id: str, label: str, message: str
) -> None:
    print(f"\n{'=' * 78}")
    print(f"{label}\n> {message!r}")
    print("=" * 78)

    decision = await planner.plan(session_id, message, db)
    print(f"  planner: action={decision.action} flags=[{', '.join(_active_flag_names(decision.flags))}]")

    if decision.action == "recommend":
        memory = MemoryService(db)
        constraints = await build_constraints(decision, session_id, memory)
        if isinstance(constraints, ConflictOverride):
            print(f"  constraint conflict -> {constraints.followup_question}")
            return
        result = await recommendation_service.generate_recommendations(
            profile, message, None, session_id, db,
            plan=decision, constraints=constraints,
        )
        _print_funnel(result.get("verification_counts") or {})
        print(f"  summary: {result.get('summary')}")
        items = result.get("items") or []
        if not items:
            print("  (no tracks delivered)")
        for item in items:
            print(f"    - {item.get('artist')} - {item.get('title')} :: {item.get('reason')}")
        return

    if decision.action == "ask_followup":
        print(f"  -> {decision.followup_question or planner.FALLBACK_FOLLOWUP_EN}")
        return

    if decision.action == "update_profile":
        print(f"  -> update_profile requested ({decision.feedback_summary!r}); skipped by this harness")
        return

    print(f"  -> chitchat (fallback_reason={decision.fallback_reason})")


async def _cleanup(db: AsyncSession, session_id: str, watermark: datetime) -> None:
    conv_ids = (
        (await db.execute(select(Conversation.id).where(Conversation.session_id == session_id)))
        .scalars().all()
    )
    msg_result = await db.execute(
        delete(Message)
        .where(Message.conversation_id.in_(conv_ids), Message.created_at >= watermark)
        .returning(Message.id)
    )
    rec_result = await db.execute(
        delete(Recommendation)
        .where(Recommendation.session_id == session_id, Recommendation.created_at >= watermark)
        .returning(Recommendation.id)
    )
    deleted_msgs = len(msg_result.fetchall())
    deleted_recs = len(rec_result.fetchall())
    await db.commit()
    print(f"\nCleanup: removed {deleted_msgs} message(s) and {deleted_recs} recommendation(s) "
          f"created during this run. Blocklist and conversation history restored.")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=int, default=None, help="1-based profile index, skips the prompt")
    parser.add_argument("--keep", action="store_true", help="keep this run's writes instead of cleaning up")
    parser.add_argument(
        "--verbose", action="store_true",
        help="DEBUG-level logging: full LLM prompts/raw responses, bio/members "
             "gap-fill, seed MB resolution, and hint fan-out results",
    )
    args = parser.parse_args()

    if args.verbose:
        os.environ["LOG_LEVEL"] = "debug"
    configure_logging()

    print("Test mode: proposer/profile/responder forced to Groq (openai/gpt-oss-120b). "
          "Gemini is never called by this script. Prompts run strictly sequentially, "
          "one provider call chain at a time, to respect rate limits.")
    if args.verbose:
        print("Verbose mode: DEBUG logging enabled (full prompts, raw LLM responses, "
              "seed/hint resolution, bio/members gap-fill).")

    async with SessionLocal() as db:
        profiles = await _load_profiles(db)
        if not profiles:
            print("No profiles found in the DB. Create one via /generate first.")
            return
        profile = profiles[_choose_profile_index(profiles, args.profile)]
        session_id = profile.session_id  # captured now, while profile is fresh
        print(f"\nUsing session {session_id}")

        prompts = _build_test_prompts(profile)
        watermark = datetime.now(timezone.utc)
        print(f"Running {len(prompts)} test prompts...")

        for i, (label, message) in enumerate(prompts):
            try:
                await _run_prompt(db, profile, session_id, label, message)
            except Exception as exc:  # one bad prompt should not kill the batch
                print(f"  ERROR: {type(exc).__name__}: {exc}")
                await db.rollback()
                # Rollback expires every ORM object the session tracked; refresh
                # `profile` explicitly (the awaitable-safe way) so later prompts
                # don't touch an expired attribute outside an async context.
                await db.refresh(profile)
            if i < len(prompts) - 1:
                await asyncio.sleep(_PROMPT_DELAY_S)

        if args.keep:
            print("\n--keep set: this run's messages and recommendations were left in place.")
        else:
            await _cleanup(db, profile.session_id, watermark)


if __name__ == "__main__":
    asyncio.run(main())
