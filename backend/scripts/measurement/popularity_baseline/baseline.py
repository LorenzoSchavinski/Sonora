"""Q5 baseline: the proposer model alone, given the profile lines the proposer saw
on the matching Sonora run, asked for as many tracks as Sonora delivered."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from app.llm.base import LLMMessage, extract_json_object, strip_code_fence
from app.llm.roles import get_llm_for_role, role_assignment
from app.services.proposer import _MAX_TOKENS, _TEMPERATURE
from scripts.measurement.catalog_resolution.fixture import load_requests
from scripts.measurement.shared.jsonl_log import append_row, read_rows
from scripts.measurement.shared.retry import WAIT_SECONDS, StillBusy, retry_while_busy

_PROFILE_PREFIXES = ("Listener profile", "Listener avoids", "Novelty profile genres", "Exploration")


def profile_lines(proposer_prompt: str) -> list[str]:
    """The taste the proposer was shown: the profile block plus avoid and novelty lines."""
    lines, inside = [], False
    for line in proposer_prompt.splitlines():
        if line.startswith(_PROFILE_PREFIXES):
            lines.append(line)
            inside = line.startswith("Listener profile")
        elif inside and line.startswith("  "):
            lines.append(line)
        else:
            inside = False
    return lines


def build_prompt(message: str, profile: list[str], count: int) -> str:
    return "\n".join([
        f"Recommend {count} tracks for this listener's request.",
        "",
        *profile,
        "",
        f"Request: {message}",
        "",
        f'Answer with only a JSON object: {{"tracks": [{{"artist": "...", "title": "..."}}]}} holding exactly {count} tracks.',
    ])


def _parse(content: str) -> list[dict] | None:
    text = strip_code_fence(content.strip())
    try:
        value = json.loads(text if text.startswith("{") else extract_json_object(text))
    except (json.JSONDecodeError, ValueError):
        return None
    tracks = value.get("tracks") if isinstance(value, dict) else None
    return [t for t in tracks if isinstance(t, dict)] if isinstance(tracks, list) else None


async def run(sonora_runs: Path, out: Path, pace_seconds: float) -> int:
    messages = {r["id"]: r["message"] for r in load_requests()}
    done = {(row["request_id"], row["rep"]) for row in read_rows(out)}
    pending = [row for row in read_rows(sonora_runs) if (row["request_id"], row["rep"]) not in done]
    llm = get_llm_for_role("proposer")
    model = ":".join(role_assignment()["proposer"])
    print(f"{len(done)} on disk, {len(pending)} pending, model {model} -> {out}")
    for index, sonora in enumerate(pending):
        count = len(sonora["delivered"])
        row = {
            "request_id": sonora["request_id"], "rep": sonora["rep"], "model": model,
            "at": datetime.now(timezone.utc).isoformat(), "count": count, "tracks": [], "error": None,
        }
        if count and sonora["proposer_prompt"]:
            if index:
                await asyncio.sleep(pace_seconds)
            prompt = build_prompt(messages[sonora["request_id"]], profile_lines(sonora["proposer_prompt"]), count)
            row["prompt"] = prompt
            try:
                response = await retry_while_busy(
                    lambda: llm.generate(
                        [LLMMessage(role="user", content=prompt)], temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS
                    ),
                    busy_error=lambda exc: "429" in str(exc) or "503" in str(exc),
                    on_wait=lambda: print(f"  {sonora['request_id']} rep{sonora['rep']}: busy, waiting {WAIT_SECONDS}s"),
                )
            except StillBusy as busy:
                print(f"\nSTOPPED at {sonora['request_id']} rep{sonora['rep']}: busy {busy.attempts} times\nrerun to resume")
                return 1
            row["raw"] = response.content
            tracks = _parse(response.content)
            if tracks is None:
                row["error"] = "unparseable"
            else:
                row["tracks"] = [{"artist": str(t.get("artist", "")), "title": str(t.get("title", ""))} for t in tracks]
        else:
            row["error"] = "sonora delivered nothing"
        append_row(out, row)
        print(f"  [{index + 1}/{len(pending)}] {row['request_id']} rep{row['rep']}: {len(row['tracks'])}/{count} {row['error'] or ''}")
    return 0
