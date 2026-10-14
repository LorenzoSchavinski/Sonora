"""Extract and enrich each manifest playlist once, so every arm and rep reads the same tracks."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.catalog import mb_lookup
from app.services.playlist_import_service import deduplicate_tracks, extract_tracks_from_playlist
from scripts.measurement.profile_ablation.artifacts import summary_path, tracks_path, write_json

MANIFEST_PATH = Path(__file__).resolve().parent / "playlists.json"


def load_manifest(path: Path) -> list[dict[str, str]]:
    playlists = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(playlists, list) or not playlists:
        raise ValueError(f"{path}: manifest must be a non-empty list")
    for entry in playlists:
        if not isinstance(entry, dict) or set(entry) != {"id", "label", "url"} or not all(
            isinstance(value, str) and value.strip() for value in entry.values()
        ):
            raise ValueError(f"{path}: every entry must be exactly {{id, label, url}} strings: {entry!r}")
    ids = [entry["id"] for entry in playlists]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: playlist ids must be unique")
    return playlists


def coverage(tracks: list[dict]) -> dict[str, float]:
    """Share of tracks the cascade gave any genre, any tag, or a country."""
    total = len(tracks)
    return {
        field: round(sum(1 for track in tracks if track.get(field)) / total, 3) if total else 0.0
        for field in ("genres", "tags", "country")
    }


async def fetch(manifest: Path, root: Path) -> int:
    playlists = load_manifest(manifest)
    entries: list[dict] = []
    try:
        for playlist in playlists:
            try:
                tracks, truncated, catalog = await extract_tracks_from_playlist(playlist["url"])
            except Exception as exc:
                # One bad playlist must not cost the enrichment of the others.
                error = f"{type(exc).__name__}: {exc}"
                print(f"{playlist['id']}: FAILED {error}")
                entries.append({**playlist, "ok": False, "error": error})
                continue
            tracks = deduplicate_tracks(tracks)
            write_json(tracks_path(root, playlist["id"]), tracks)
            entry = {
                **playlist,
                "ok": True,
                "error": None,
                "catalog": catalog,
                "truncated": truncated,
                "track_count": len(tracks),
                "coverage": coverage(tracks),
            }
            entries.append(entry)
            print(f"{playlist['id']}: {len(tracks)} tracks, coverage {entry['coverage']}")
    finally:
        await mb_lookup.close_pool()
    write_json(
        summary_path(root),
        {"fetched_at": datetime.now(timezone.utc).isoformat(), "playlists": entries},
    )
    failed = [entry["id"] for entry in entries if not entry["ok"]]
    print(f"fetched {len(entries) - len(failed)}/{len(entries)} -> {root}")
    if failed:
        print(f"failed: {', '.join(failed)}")
    return 1 if failed else 0
