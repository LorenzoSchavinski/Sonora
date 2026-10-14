"""report.json with every number, report.md for reading the arms side by side."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from scripts.measurement.shared.jsonl_log import read_rows
from scripts.measurement.profile_ablation.arms import ARMS
from scripts.measurement.profile_ablation.artifacts import (
    fetched_playlists,
    read_json,
    runs_path,
    tracks_path,
    write_json,
)
from scripts.measurement.profile_ablation.metrics import cell_metrics, playlist_facts, terms

_SUMMARY_COLUMNS = (
    ("reps_ok", "reps ok"),
    ("genre_count", "genres"),
    ("empty_genre_rate", "empty genres"),
    ("instrument_count", "instruments"),
    ("artists_core_count", "artists_core"),
    ("artists_not_in_playlist", "not in playlist"),
    ("core_recall", "2+ track recall"),
    ("genre_consistency", "genre jaccard"),
    ("artists_core_consistency", "artists jaccard"),
)
_LIST_FIELDS = ("genres", "artists_core", "instruments", "avoid")
_RUBRIC = (
    "genre accuracy: the genres describe what the playlist actually sounds like",
    "specificity: the profile names scenes and traits, not generic labels",
    "hallucination: 5 means no invented artists, genres, or facts",
    "usefulness: a recommender could act on this profile",
)


def _cell(value: object) -> str:
    if value is None:
        return "n/a"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(header: list[str], rows: list[list[object]]) -> list[str]:
    return [
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
        *("| " + " | ".join(_cell(value) for value in row) + " |" for row in rows),
    ]


def _quote(text: object) -> list[str]:
    if not isinstance(text, str) or not text.strip():
        return ["> (empty)"]
    return [f"> {line}" if line.strip() else ">" for line in text.splitlines()]


def _first_rep_block(entry: dict, first: dict[str, dict | None]) -> list[str]:
    lines = [f"## {entry['label']} (`{entry['id']}`)", ""]
    lines.append(
        f"{entry['track_count']} tracks, coverage genres {entry['coverage']['genres']}, "
        f"tags {entry['coverage']['tags']}, country {entry['coverage']['country']}"
    )
    lines.append("")
    features = {
        arm: (row["canonical_taste_features"] if row and row["canonical_taste_features"] else {})
        for arm, row in first.items()
    }
    lines += _table(
        ["field", *ARMS],
        [[field, *(", ".join(terms(features[arm], field)) or "-" for arm in ARMS)] for field in _LIST_FIELDS],
    )
    for arm in ARMS:
        row = first[arm]
        lines += ["", f"### {arm}", ""]
        if row is None:
            lines.append("no rep 1 row")
            continue
        if row["error"]:
            lines.append(f"error: {row['error']}")
        parsed = row["parsed"] if isinstance(row["parsed"], dict) else {}
        lines += ["display_text:", "", *_quote(parsed.get("display_text")), ""]
        lines += ["recommendation_brief:", "", *_quote(features[arm].get("recommendation_brief"))]
    return lines + [""]


def write_report(root: Path) -> int:
    rows = read_rows(runs_path(root))
    if not rows:
        print(f"no rows in {runs_path(root)}")
        return 1
    by_cell: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in sorted(rows, key=lambda row: row["rep"]):
        by_cell[(row["playlist"], row["arm"])].append(row)

    playlists = fetched_playlists(root)
    cells: list[dict] = []
    for entry in playlists:
        facts = playlist_facts(read_json(tracks_path(root, entry["id"])))
        for arm in ARMS:
            reps = by_cell.get((entry["id"], arm), [])
            answered = [row["canonical_taste_features"] for row in reps if row["canonical_taste_features"]]
            cells.append(
                {
                    "playlist": entry["id"],
                    "arm": arm,
                    "reps_total": len(reps),
                    "reps_ok": len(answered),
                    "fallback_served": sum(1 for row in reps if row["served_by"] == "fallback"),
                    **cell_metrics(answered, facts),
                }
            )

    served = sorted({row["served_model"] for row in rows})
    requested = sorted({f"{row['requested']['primary']} (fallback {row['requested']['fallback']})" for row in rows})
    write_json(
        root / "report.json",
        {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "requested": requested,
            "served_models": served,
            "playlists": playlists,
            "cells": cells,
        },
    )

    labels = {entry["id"]: entry["label"] for entry in playlists}
    lines = [
        "# profile ablation",
        "",
        f"requested: {', '.join(requested)}; served: {', '.join(served)}; rows: {len(rows)}",
        "",
        "## rubric",
        "",
        *(f"- {criterion}" for criterion in _RUBRIC),
        "",
        "Score each 1 to 5 from the rep 1 blocks below.",
        "",
        *_table(
            ["playlist", "arm", "genre accuracy", "specificity", "hallucination", "usefulness", "notes"],
            [[labels[entry["id"]], arm, " ", " ", " ", " ", " "] for entry in playlists for arm in ARMS],
        ),
        "",
        "## summary",
        "",
        "Medians over reps. 2+ track recall: share of playlist artists with 2+ tracks named in artists_core.",
        "",
        *_table(
            ["playlist", "arm", *(title for _, title in _SUMMARY_COLUMNS)],
            [[labels[cell["playlist"]], cell["arm"], *(cell[field] for field, _ in _SUMMARY_COLUMNS)] for cell in cells],
        ),
        "",
    ]
    for entry in playlists:
        first = {
            arm: next((row for row in by_cell.get((entry["id"], arm), []) if row["rep"] == 1), None)
            for arm in ARMS
        }
        lines += _first_rep_block(entry, first)
    (root / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"report -> {root / 'report.md'}")
    return 0
