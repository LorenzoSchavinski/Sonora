"""End-to-end v2 pipeline test harness. Dev/diagnostic tool, not part of the app.

Run from the repo root:
    uv run python backend/scripts/e2e_recommend_test.py [--profile N] [--keep] [--reps N] [--pause SECONDS]

Interactively pick a stored profile (or pass --profile N to skip the prompt),
then run a fixed battery of test messages through the real v2 pipeline, the
same orchestration api/recommendations.py uses, printing the planner's flags,
the funnel counts, the per-stage timings and the final picks per prompt. Each
prompt also emits one telemetry record line; --reps repeats the battery, since
a single sample per prompt cannot produce a p95.

LLM roles come from the ambient .env exactly like the server, so what this
measures is what the running configuration actually does.

Persistence is real: each response is enqueued and committed before the next
prompt, then deleted at the end so the blocklist and history return to their
pre-run state. Pass --keep to leave the writes in place. Only recommend turns
persist here: the other actions are printed rather than executed, so their rows
carry persistence_state=not_started by design.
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
# encode most track titles/artists or the section markers below.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.logging_config import configure_logging  # noqa: E402
from app.models.conversation import Conversation, Message  # noqa: E402
from app.models.persistence_job import PersistenceJob  # noqa: E402
from app.models.profile import UserProfile  # noqa: E402
from app.models.recommendation import Recommendation  # noqa: E402
from app.services import conversation_service, planner, recommendation_service  # noqa: E402
from app.services.constraints import ConflictOverride, build_constraints  # noqa: E402
from app.services.memory_service import MemoryService  # noqa: E402
from app.services.persistence_handler import persist_response_job  # noqa: E402
from app.services.planner import PlanFlags  # noqa: E402
from app.services.persistence_outbox import PersistenceOutbox  # noqa: E402
from app.services.request_telemetry import RequestRecord, emit_persistence_job  # noqa: E402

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
        print(f"[{i}] user={p.user_id}")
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
        ("baseline, no explicit flags (profile-only)",
         "recommend me something based on my profile"),
        ("similar_to_artists",
         f"something similar to {artist}"),
        ("more_by_artist (focus branch)",
         f"more by {artist}"),
        ("wants_novelty",
         "surprise me, something outside my usual taste"),
        ("genres_wanted exclusive",
         f"only {genre}, nothing else"),
    ]


def _print_funnel(counts: dict) -> None:
    parts = [f"{k}={counts[k]}" for k in _FUNNEL_ORDER if k in counts]
    extra = [f"{k}={v}" for k, v in counts.items() if k not in _FUNNEL_ORDER]
    print("  funnel: " + " ".join(parts + extra) if (parts or extra) else "  funnel: (empty)")


def _print_timings(record: RequestRecord) -> None:
    parts = [f"{name}={seconds:.2f}s" for name, seconds in record.timings.items()]
    print(f"  timings: {' '.join(parts)} total={record.total:.2f}s")
    for stage, section in record.substages.items():
        inner = " ".join(
            f"{name}={t.total:.2f}s/max{t.max:.2f}s/x{t.calls}"
            for name, t in section.items()
        )
        print(f"    {stage}: {inner}")


async def _run_prompt(
    db: AsyncSession,
    profile: UserProfile,
    profile_id: int,
    label: str,
    message: str,
    outbox: PersistenceOutbox | None = None,
) -> None:
    print(f"\n{'=' * 78}")
    print(f"{label}\n> {message!r}")
    print("=" * 78)

    # This harness bypasses the HTTP route, so it owns the record the route
    # would. Emitted in the `finally` for exactly one row per prompt whatever
    # the planner chose.
    record = RequestRecord()
    try:
        conversation = await conversation_service.create_or_reuse_draft(db, profile_id)
        with record.stage("planner"):
            decision = await planner.plan(
                profile_id, conversation.id, message, db, record
            )
        print(f"  planner: action={decision.action} flags=[{', '.join(_active_flag_names(decision.flags))}]")

        if decision.action == "recommend":
            memory = MemoryService(db)
            with record.stage("constraint_builder"):
                constraints = await build_constraints(
                    decision, profile_id, memory, record,
                    conversation_id=conversation.id,
                )
            if isinstance(constraints, ConflictOverride):
                # The row reports the action actually answered, same as the route.
                record.planner_action = "ask_followup"
                record.conflict_override = constraints.reason
                print(f"  constraint conflict -> {constraints.followup_question}")
                return
            result = await recommendation_service.generate_recommendations(
                message, None, profile_id, db, conversation,
                plan=decision,
                constraints=constraints,
                record=record,
                outbox=outbox,
            )
            # Block on the persistence job so the funnel below reflects the
            # persisted turn, not a still-queued one.
            await outbox.wait_for_job(record.request_id, timeout=10.0)
            _print_funnel(result.get("verification_counts") or {})
            _print_timings(record)
            if record.outcome != "ok":
                # Set inside the pipeline, same as under the route: a turn that
                # delivered nothing because our own side broke.
                print(f"  outcome: {record.outcome} ({record.error})")
            print(f"  summary: {result.get('summary')}")
            items = result.get("items") or []
            if not items:
                print("  (no tracks delivered)")
            for item in items:
                print(f"    - {item.get('artist')} - {item.get('title')} :: {item.get('reason')}")
            return

        if decision.action == "ask_followup":
            print(f"  -> {decision.followup_question}")
            return

        if decision.action == "update_profile":
            # The route would run a profile-LLM call and commit here; this
            # harness never mutates the profile, so the stage is marked skipped.
            record.outcome = "skipped"
            print(f"  -> update_profile requested ({decision.feedback_summary!r}); skipped by this harness")
            return

        # A planner outage is answered deterministically with no LLM call, so it
        # is the route's error row, not a responder call this harness skipped.
        if decision.fallback_reason == "provider_error":
            record.outcome = "error"
            record.error = "planner_provider_outage"
        else:
            record.outcome = "skipped"
        print(
            f"  -> chitchat (fallback_reason={decision.fallback_reason}) "
            f"outcome={record.outcome}"
        )
    except BaseException as exc:
        # Same classification the route applies, so a crashed or interrupted
        # prompt is never written out as a clean turn.
        record.failed(exc)
        raise
    finally:
        record.emit()


async def _cleanup(db: AsyncSession, profile_id: int, watermark: datetime) -> None:
    conv_ids = (
        (await db.execute(select(Conversation.id).where(Conversation.profile_id == profile_id)))
        .scalars().all()
    )
    # Delete order follows the FKs: recommendations.message_id references
    # messages.id, so messages go last. This harness never writes Feedback.
    rec_result = await db.execute(
        delete(Recommendation)
        .where(Recommendation.profile_id == profile_id, Recommendation.created_at >= watermark)
        .returning(Recommendation.id)
    )
    job_result = await db.execute(
        delete(PersistenceJob)
        .where(PersistenceJob.profile_id == profile_id, PersistenceJob.created_at >= watermark)
        .returning(PersistenceJob.id)
    )
    msg_result = await db.execute(
        delete(Message)
        .where(Message.conversation_id.in_(conv_ids), Message.created_at >= watermark)
        .returning(Message.id)
    )
    deleted_recs = len(rec_result.fetchall())
    deleted_jobs = len(job_result.fetchall())
    deleted_msgs = len(msg_result.fetchall())
    await db.commit()
    print(
        f"\nCleanup: removed {deleted_msgs} message(s), {deleted_recs} recommendation(s), "
        f"and {deleted_jobs} persistence job(s) created during this run. "
        "Blocklist and conversation history restored."
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=int, default=None, help="1-based profile index, skips the prompt")
    parser.add_argument("--keep", action="store_true", help="keep this run's writes instead of cleaning up")
    parser.add_argument(
        "--reps", type=int, default=1,
        help="repeat the whole prompt battery N times; one sample per prompt "
             "cannot produce a p95",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="DEBUG-level logging: full LLM prompts/raw responses, bio/members "
             "gap-fill, seed MB resolution, and hint fan-out results",
    )
    parser.add_argument(
        "--pause", type=float, default=60.0,
        help="seconds to sleep between consecutive turns, courtesy pause for "
             "provider rate limits (not before the first turn, not after the last)",
    )
    args = parser.parse_args()
    if args.reps < 1:
        parser.error("--reps must be at least 1")

    if args.verbose:
        os.environ["LOG_LEVEL"] = "debug"
    configure_logging()

    settings = get_settings()
    print(f"LLM roles from .env: planner={settings.PLANNER_PROVIDER}/{settings.PLANNER_MODEL or '(default)'} "
          f"proposer={settings.PROPOSER_PROVIDER}/{settings.PROPOSER_MODEL} "
          f"responder={settings.RESPONDER_PROVIDER}/{settings.RESPONDER_MODEL} "
          f"profile={settings.PROFILE_PROVIDER}/{settings.PROFILE_MODEL}. "
          "Prompts run strictly sequentially, one provider call chain at a time, "
          "to respect rate limits.")
    if args.verbose:
        print("Verbose mode: DEBUG logging enabled (full prompts, raw LLM responses, "
              "seed/hint resolution, bio/members gap-fill).")

    outbox = PersistenceOutbox(SessionLocal, persist_response_job, emit_persistence_job)
    await outbox.start()
    try:
        async with SessionLocal() as db:
            profiles = await _load_profiles(db)
            if not profiles:
                print("No profiles found in the DB. Create one via /generate first.")
                return
            profile = profiles[_choose_profile_index(profiles, args.profile)]
            user_id = profile.user_id  # captured now, while profile is fresh
            print(f"\nUsing user {user_id}")

            prompts = _build_test_prompts(profile)
            # Taken once, before the first rep: cleanup deletes everything written
            # after it, so every rep's writes are covered by the single sweep.
            watermark = datetime.now(timezone.utc)
            print(f"Running {len(prompts)} test prompts x {args.reps} rep(s)...")

            for rep in range(1, args.reps + 1):
                for i, (label, message) in enumerate(prompts):
                    # Before each prompt rather than after, so reps stay spaced
                    # and no run ends on a pointless sleep. Vercel and Groq free
                    # tiers rate-limit per minute, so a default of 60s clears one.
                    if rep > 1 or i > 0:
                        print(f"pausing {args.pause:g}s for provider rate limits")
                        await asyncio.sleep(args.pause)
                    try:
                        await _run_prompt(
                            db,
                            profile,
                            profile.id,
                            f"[rep {rep}/{args.reps}] {label}",
                            message,
                            outbox,
                        )
                    except Exception as exc:  # one bad prompt should not kill the batch
                        print(f"  ERROR: {type(exc).__name__}: {exc}")
                        await db.rollback()
                        # Rollback expires every ORM object, so refresh `profile`
                        # before a later prompt touches it outside an async context.
                        await db.refresh(profile)

            await outbox.drain()
            if args.keep:
                print("\n--keep set: this run's messages and recommendations were left in place.")
            else:
                await _cleanup(db, profile.id, watermark)
    finally:
        await outbox.stop()


if __name__ == "__main__":
    asyncio.run(main())
