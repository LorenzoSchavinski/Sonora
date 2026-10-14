"""Last.fm listener counts for the reference sample and every Q4 artist, cached
in one json so reruns only fetch what is missing."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from app.catalog.text_normalize import normalize_dedup_key, primary_credit
from app.config import get_settings
from scripts.measurement.shared.jsonl_log import read_rows

# MusicBrainz {id, name} of the genre-stratified reference sample, one entry per draw.
REFERENCE = Path(__file__).with_name("reference_artists.json")
_API = "https://ws.audioscrobbler.com/2.0/"
_PACE_SECONDS = 0.25
_LASTFM_NOT_FOUND = 6


def reference_artists() -> list[dict]:
    return json.loads(REFERENCE.read_text(encoding="utf-8"))


def name_key(name: str) -> str:
    return "name:" + normalize_dedup_key(primary_credit(name))


async def _listeners(client: httpx.AsyncClient, params: dict) -> dict:
    """{'listeners': int} when Last.fm knows the artist, {'listeners': None} when it does not."""
    for attempt in range(4):
        response = await client.get(_API, params={
            "method": "artist.getinfo", "autocorrect": 1, "format": "json",
            "api_key": get_settings().LASTFM_API_KEY, **params,
        })
        if response.status_code in (429, 500, 502, 503):
            await asyncio.sleep(5 * (attempt + 1))
            continue
        body = response.json()
        if body.get("error") == _LASTFM_NOT_FOUND:
            return {"listeners": None}
        if "artist" in body:
            artist = body["artist"]
            return {"listeners": int(artist["stats"]["listeners"]), "matched": artist["name"]}
        raise RuntimeError(f"last.fm {params}: {body}")
    raise RuntimeError(f"last.fm kept failing for {params}")


def q4_artists(root: Path, runs: Path) -> set[str]:
    names = {d["artist"] for row in read_rows(runs) for d in row["delivered"]}
    names |= {t["artist"] for row in read_rows(root / "llm_only.jsonl") for t in row["tracks"] if t["artist"]}
    return names


async def run(root: Path, runs: Path) -> int:
    cache_path = root / "listeners.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    jobs = [("mbid:" + a["id"], {"mbid": a["id"]}, a["name"]) for a in reference_artists()]
    jobs += [(name_key(n), {"artist": primary_credit(n)}, None) for n in sorted(q4_artists(root, runs))]
    pending = [job for job in jobs if job[0] not in cache]
    print(f"{len(jobs) - len(pending)} cached, {len(pending)} to fetch")
    async with httpx.AsyncClient(timeout=20) as client:
        for index, (key, params, fallback_name) in enumerate(pending):
            result = await _listeners(client, params)
            if result["listeners"] is None and fallback_name:
                # An mbid Last.fm never linked still has a page under its name.
                result = await _listeners(client, {"artist": fallback_name})
            cache[key] = result
            if index % 50 == 0:
                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
                print(f"  {index}/{len(pending)}")
            await asyncio.sleep(_PACE_SECONDS)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
    return 0
