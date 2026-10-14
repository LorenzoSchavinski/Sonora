"""One profile call per rep x playlist x arm, one synced row per call; reruns skip rows on disk."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from app.config import get_settings
from app.llm.base import LLMMessage, extract_json_object, strip_code_fence
from app.llm.prompts.profile_prompt import PROFILE_RESPONSE_FORMAT
from app.llm.roles import (
    fallback_assignment,
    get_fallback_llm_for_role,
    get_llm_for_role,
    role_assignment,
)
from app.services.generation_jobs import _PROFILE_MAX_TOKENS, _PROFILE_TEMPERATURE
from app.services.profile_service import canonical_taste_features
from scripts.measurement.shared.jsonl_log import append_row, read_rows
from scripts.measurement.profile_ablation.arms import ARMS, build_messages
from scripts.measurement.profile_ablation.artifacts import fetched_playlists, read_json, runs_path, tracks_path

logger = logging.getLogger(__name__)

Assignment = tuple[str, str]

# The suffix LLMProvider.generate_json appends; called through generate here to keep the raw text.
_JSON_ONLY = "\n\nRespond ONLY with valid JSON, no markdown."
_BACKOFF_SECONDS = (15.0, 45.0, 135.0, 300.0)
_TRANSIENT_MARKERS = ("503", "high demand", "unavailable", "429")
_TRANSIENT_POLL_SECONDS = 60.0


class ProviderExhausted(RuntimeError):
    """Every backoff rung failed; the key stays pending for a rerun."""


def row_key(playlist_id: str, arm: str, rep: int) -> str:
    return f"{playlist_id}|{arm}|{rep}"


def label(assignment: Assignment | None) -> str | None:
    return f"{assignment[0]}:{assignment[1]}" if assignment else None


_DEFAULT_TIMEOUT_SECONDS = 180.0


def apply_profile_role(
    primary: Assignment, fallback: Assignment | None, timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS
) -> None:
    """The CLI is the only role source: no fallback clears the .env one."""
    os.environ["PROFILE_PROVIDER"], os.environ["PROFILE_MODEL"] = primary
    os.environ["PROFILE_FALLBACK_PROVIDER"], os.environ["PROFILE_FALLBACK_MODEL"] = fallback or ("", "")
    os.environ["LLM_TIMEOUT_SECONDS"] = str(timeout_seconds)
    get_settings.cache_clear()
    get_llm_for_role.cache_clear()
    get_fallback_llm_for_role.cache_clear()


def _parse(raw: str) -> dict:
    """The same extraction LLMProvider.generate_json applies."""
    text = strip_code_fence(raw.strip())
    if not text.startswith("{"):
        text = extract_json_object(text)
    return json.loads(text)


async def _generate(messages: list[LLMMessage], max_tokens: int) -> dict:
    """Primary, then the fallback once, mirroring generation_jobs.generate_profile."""
    json_messages = [*messages[:-1], LLMMessage(role="user", content=messages[-1].content + _JSON_ONLY)]
    started = perf_counter()
    try:
        response = await get_llm_for_role("profile").generate(
            json_messages, temperature=_PROFILE_TEMPERATURE, max_tokens=max_tokens,
            response_format=PROFILE_RESPONSE_FORMAT,
        )
        served_by, served, primary_error = "primary", role_assignment()["profile"], None
    except Exception as exc:
        logger.warning("profile primary generate failed: %s: %s", type(exc).__name__, str(exc)[:500])
        fallback = get_fallback_llm_for_role("profile")
        if fallback is None:
            raise
        primary_error = f"{type(exc).__name__}: {exc}"
        response = await fallback.generate(
            json_messages, temperature=_PROFILE_TEMPERATURE, max_tokens=max_tokens,
            response_format=PROFILE_RESPONSE_FORMAT,
        )
        served_by, served = "fallback", fallback_assignment("profile")
    if not response.content.strip():
        logger.warning(
            "profile response empty: finish_reason=%s usage=%s",
            getattr(response, "finish_reason", None), response.usage,
        )
    return {
        "served_by": served_by,
        "served_model": label(served),
        "primary_error": primary_error,
        "latency_ms": round((perf_counter() - started) * 1000, 1),
        "usage": response.usage,
        "raw_output": response.content,
        "max_tokens": max_tokens,
    }


async def _generate_with_backoff(
    key: str, messages: list[LLMMessage], max_wait_minutes: float, max_tokens: int
) -> tuple[dict, int]:
    retries = 0
    transient_waited = 0.0
    while True:
        try:
            return await _generate(messages, max_tokens), retries
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            # A busy model keeps polling at a fixed cadence instead of climbing the ladder.
            if any(marker in error.lower() for marker in _TRANSIENT_MARKERS):
                if transient_waited >= max_wait_minutes * 60:
                    raise ProviderExhausted(f"{key}: {error} (max-wait-minutes exceeded)") from exc
                print(f"  {key}: {error}, transient, retrying in {_TRANSIENT_POLL_SECONDS:.0f}s")
                await asyncio.sleep(_TRANSIENT_POLL_SECONDS)
                transient_waited += _TRANSIENT_POLL_SECONDS
                continue
            if retries == len(_BACKOFF_SECONDS):
                raise ProviderExhausted(f"{key}: {error}") from exc
            wait = _BACKOFF_SECONDS[retries]
            print(f"  {key}: {error}, retrying in {wait:.0f}s")
            await asyncio.sleep(wait)
            retries += 1


def _call_row(key: str, playlist_id: str, arm: str, rep: int, requested: dict, call: dict, retries: int) -> dict:
    row = {
        "key": key,
        "playlist": playlist_id,
        "arm": arm,
        "rep": rep,
        "at": datetime.now(timezone.utc).isoformat(),
        "requested": requested,
        **call,
        "retries": retries,
        "parsed": None,
        "canonical_taste_features": None,
        "error": None,
    }
    try:
        parsed = _parse(call["raw_output"])
    except json.JSONDecodeError as exc:
        row["error"] = f"parse: {exc}"
        return row
    row["parsed"] = parsed
    features = parsed.get("taste_features") if isinstance(parsed, dict) else None
    if isinstance(features, dict):
        row["canonical_taste_features"] = canonical_taste_features(features)
    else:
        row["error"] = "contract: taste_features is not an object"
    return row


async def run(
    root: Path,
    primary: Assignment,
    fallback: Assignment | None,
    reps: int,
    pace_seconds: float,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    max_wait_minutes: float = 30.0,
    max_tokens: int = _PROFILE_MAX_TOKENS,
) -> int:
    apply_profile_role(primary, fallback, timeout_seconds)
    requested = {"primary": label(primary), "fallback": label(fallback)}
    out = runs_path(root)
    existing = read_rows(out)
    foreign = {(row["requested"]["primary"], row["requested"]["fallback"]) for row in existing} - {
        (requested["primary"], requested["fallback"])
    }
    if foreign:
        print(f"{out} holds rows for another role assignment {sorted(foreign)}; use a new --dir")
        return 1
    done = {row["key"] for row in existing}

    playlists = fetched_playlists(root)
    # Built before the first call, so prompt drift fails before any provider spend.
    messages = {
        (entry["id"], arm): build_messages(arm, read_json(tracks_path(root, entry["id"])))
        for entry in playlists
        for arm in ARMS
    }
    # Reps outermost, so a run that stops early still covers every arm of every playlist once.
    plan = [
        (entry["id"], arm, rep)
        for rep in range(1, reps + 1)
        for entry in playlists
        for arm in ARMS
    ]
    pending = [unit for unit in plan if row_key(*unit) not in done]
    print(
        f"profile={requested['primary']} fallback={requested['fallback']} | "
        f"{len(playlists)} playlist(s) x {len(ARMS)} arm(s) x {reps} rep(s): "
        f"{len(plan) - len(pending)} on disk, {len(pending)} pending, pace {pace_seconds:.0f}s -> {out}"
    )

    for index, (playlist_id, arm, rep) in enumerate(pending):
        if index:
            await asyncio.sleep(pace_seconds)
        key = row_key(playlist_id, arm, rep)
        try:
            call, retries = await _generate_with_backoff(
                key, messages[(playlist_id, arm)], max_wait_minutes, max_tokens
            )
        except ProviderExhausted as exc:
            print(f"\nSTOPPED: {exc}\n{index}/{len(pending)} written this run; rerun to resume from {key}")
            return 1
        row = _call_row(key, playlist_id, arm, rep, requested, call, retries)
        append_row(out, row)
        status = f"ERROR {row['error']}" if row["error"] else "ok"
        print(
            f"  [{index + 1}/{len(pending)}] {key}: {status} {row['latency_ms'] / 1000:.1f}s "
            f"via {row['served_by']} {row['served_model']}"
        )
    print(f"done -> {out}")
    return 0
