"""Q2 runner: each request through the production route against the db copy,
one jsonl row per (request, rep) with every proposal's fate. Reruns resume."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from fastapi import HTTPException

from app.api.recommendations import RecommendationsRequest, recommend
from app.database import SessionLocal
from app.services import conversation_service
from scripts.measurement.catalog_resolution import trace
from scripts.measurement.catalog_resolution.fixture import load_requests
from scripts.measurement.shared.jsonl_log import append_row, read_rows
from scripts.measurement.shared.retry import WAIT_SECONDS, StillBusy, retry_while_busy


def _fates(t: trace.Trace, delivered_ids: set[str]) -> list[dict]:
    by_key = {key: cid for cid, key in t.verified_ids.items() if key}
    fates = []
    for artist, title in (t.batch or {}).get("tracks", []):
        key = (artist, title)
        search = t.search.get(key, {})
        cid = by_key.get(key)
        outcome = search.get("outcome")
        if outcome == "healthy_empty":
            fate = "not_found"
        elif outcome == "ambiguous":
            fate = "no_strict_match"
        elif outcome in ("mixed_failure", "total_failure"):
            fate = "search_error"
        elif not search.get("has_url"):
            fate = "no_preview"
        elif not search.get("has_id"):
            fate = "invalid_source_id"
        elif cid is None:
            fate = "dedup"
        elif cid in t.seen_dropped:
            fate = "seen_blocklist"
        elif cid in t.gate_reason:
            fate = f"gate_{t.gate_reason[cid]}"
        else:
            fate = "delivered" if cid in delivered_ids else "resolved_not_selected"
        fates.append({"artist": artist, "title": title, "fate": fate, "candidate_id": cid, **search})
    return fates


async def _one(request: dict, profile_id: int) -> tuple[trace.Trace, dict | None, str | None, float]:
    t = trace.start()
    started = perf_counter()
    async with SessionLocal() as db:
        # A fresh chat per turn, so no request sees another's history.
        conversation = await conversation_service.create_or_reuse_draft(db, profile_id)
        await db.commit()
        payload = RecommendationsRequest(conversation_id=conversation.id, message=request["message"])
        try:
            response = await recommend(payload, profile_id=profile_id, db=db)
            error = None
        except HTTPException as exc:
            response, error = None, f"HTTP {exc.status_code}: {exc.detail}"
    return t, response, error, perf_counter() - started


def _rate_limited(t: trace.Trace) -> bool:
    return any(call["served"] == "fallback" or "429" in (call["error"] or "") for call in t.proposer_calls)


async def run(out: Path, profile_id: int, reps: int, pace_seconds: float) -> int:
    trace.install()
    done = {(row["request_id"], row["rep"]) for row in read_rows(out)}
    pending = [(r, rep) for rep in range(1, reps + 1) for r in load_requests() if (r["id"], rep) not in done]
    print(f"profile {profile_id} | {len(done)} on disk, {len(pending)} pending -> {out}")
    for index, (request, rep) in enumerate(pending):
        if index:
            await asyncio.sleep(pace_seconds)
        try:
            # The fallback would answer on another model; wait the shared quota out instead.
            t, response, error, seconds = await retry_while_busy(
                lambda: _one(request, profile_id),
                busy_result=lambda turn: _rate_limited(turn[0]),
                on_wait=lambda: print(f"  {request['id']} rep{rep}: proposer rate limited, waiting {WAIT_SECONDS}s"),
            )
        except StillBusy as busy:
            print(f"\nSTOPPED at {request['id']} rep{rep}: proposer rate limited {busy.attempts} times\nrerun to resume")
            return 1
        items = (response or {}).get("items") or []
        delivered_ids = {item["id"] for item in items}
        fates = _fates(t, delivered_ids)
        proposal_of = {f["candidate_id"]: [f["artist"], f["title"]] for f in fates if f["candidate_id"]}
        row = {
            "request_id": request["id"],
            "rep": rep,
            "at": datetime.now(timezone.utc).isoformat(),
            "seconds": round(seconds, 1),
            "error": error,
            "provider_failures": dict(t.provider_failures),
            "plan": t.plan,
            "proposer_calls": [{k: v for k, v in c.items() if k != "content"} for c in t.proposer_calls],
            "proposer_raw": t.proposer_calls[-1].get("content") if t.proposer_calls else None,
            "batch": {k: v for k, v in (t.batch or {}).items() if k != "tracks"},
            "proposals": fates,
            "delivered": [
                {
                    "id": item["id"],
                    "artist": item["artist"],
                    "title": item["title"],
                    "album": item["album"],
                    "source": item["source"],
                    "source_id": item["source_id"],
                    "external_url": item["external_url"],
                    "proposed": proposal_of.get(item["id"]),
                }
                for item in items
            ],
            "summary": (response or {}).get("summary"),
            "proposer_prompt": t.proposer_prompt,
        }
        append_row(out, row)
        counts: dict[str, int] = {}
        for f in fates:
            counts[f["fate"]] = counts.get(f["fate"], 0) + 1
        print(f"  [{index + 1}/{len(pending)}] {request['id']} rep{rep}: {len(items)} delivered {counts} {seconds:.0f}s {error or ''}")
    return 0
