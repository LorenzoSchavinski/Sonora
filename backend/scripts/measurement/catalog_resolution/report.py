"""Q2 report.md from the raw turn rows."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from statistics import median

from scripts.measurement.catalog_resolution.rows import runs_path
from scripts.measurement.shared.jsonl_log import read_rows

RESOLVED = ("delivered", "resolved_not_selected")


def _failures(row: dict) -> dict:
    """A row without provider_failures counts as having no failures."""
    return row.get("provider_failures", {})


def _spotify_throttled(row: dict) -> bool:
    return "spotify" in _failures(row)


def degraded(row: dict) -> bool:
    """Spotify failing alone is throttling; any other provider failing degrades the turn."""
    return any(provider != "spotify" for provider in _failures(row))


def _pct(part: int, whole: int) -> str:
    return f"{part}/{whole} = {100 * part / whole:.1f}%" if whole else "n/a"


def _resolution(rows: list[dict]) -> tuple[int, int]:
    props = [p for r in rows for p in r["proposals"]]
    extra = sum(r["batch"].get("blocklisted", 0) + r["batch"].get("malformed", 0) for r in rows)
    return sum(p["fate"] in RESOLVED for p in props), len(props) + extra


def health(rows: list[dict]) -> str:
    groups = {
        "clean": [r for r in rows if not _failures(r)],
        "spotify 429 only": [r for r in rows if _spotify_throttled(r) and not degraded(r)],
        "degraded (other provider failed)": [r for r in rows if degraded(r)],
    }
    failures = Counter()
    for r in rows:
        failures.update(_failures(r))
    lines = [
        "## provider health",
        "",
        f"failure warnings per provider, all rows: {dict(failures)}",
        "",
        "| rows | n | proposals resolved | fates | delivered by catalog |",
        "|---|---|---|---|---|",
    ]
    for name, group in groups.items():
        fates = Counter(p["fate"] for r in group for p in r["proposals"])
        sources = Counter(d["source"] for r in group for d in r["delivered"])
        lines.append(f"| {name} | {len(group)} | {_pct(*_resolution(group))} | {dict(fates)} | {dict(sources)} |")
    return "\n".join(lines) + "\n"


def q2(rows: list[dict]) -> str:
    delivered = [d for row in rows for d in row["delivered"]]
    ok = [d for d in delivered if d["source_id"] and d["external_url"] and d["proposed"]]
    fates = Counter(p["fate"] for row in rows for p in row["proposals"])
    fates["proposer_blocklisted"] = sum(row["batch"].get("blocklisted", 0) for row in rows)
    fates["proposer_malformed"] = sum(row["batch"].get("malformed", 0) for row in rows)
    total = sum(fates.values())
    resolved = sum(fates[f] for f in RESOLVED)
    calls = [c for row in rows for c in row["proposer_calls"]]
    lines = [
        "# Q2 catalog resolution",
        "",
        f"runs: {len(rows)} (requests x reps); errors: {sum(1 for r in rows if r['error'])}; "
        f"non-recommend plans: {sum(1 for r in rows if (r['plan'] or {}).get('action') != 'recommend')}; "
        f"runs delivering nothing: {sum(1 for r in rows if not r['delivered'])}",
        "",
        "| check | result | threshold |",
        "|---|---|---|",
        f"| delivered tracks resolved in a catalog | {_pct(len(ok), len(delivered))} | 100% |",
        f"| proposals resolved without rule violation | {_pct(resolved, total)} | >=70% |",
        f"| proposer finish_reason=length | {sum(c['finish_reason'] == 'length' for c in calls)} of {len(calls)} calls | report |",
        "",
        "## proposal fates",
        "",
        "| fate | count | share |",
        "|---|---|---|",
        *(f"| {fate} | {n} | {100 * n / total:.1f}% |" for fate, n in fates.most_common()),
        "",
        "## per rep",
        "",
        "| rep | proposals resolved | delivered |",
        "|---|---|---|",
    ]
    for rep in sorted({r["rep"] for r in rows}):
        rep_rows = [r for r in rows if r["rep"] == rep]
        lines.append(f"| {rep} | {_pct(*_resolution(rep_rows))} | "
                     f"{sum(len(r['delivered']) for r in rep_rows)} |")
    lines += ["", "## per request (all reps)", "", "| request | plan genres / countries / seeds | proposals resolved | delivered |", "|---|---|---|---|"]
    for rid in sorted({r["request_id"] for r in rows}):
        req = [r for r in rows if r["request_id"] == rid]
        plan = req[0]["plan"] or {}
        lines.append(f"| {rid} | {plan.get('genres_wanted')} / {plan.get('countries')} / {plan.get('similar_to_artists')} | "
                     f"{_pct(*_resolution(req))} | {[len(r['delivered']) for r in req]} |")
    seconds = [r["seconds"] for r in rows]
    tokens = sum((c["usage"] or {}).get("total_tokens", 0) for c in calls)
    lines += ["", f"time per turn: median {median(seconds):.0f}s, total {sum(seconds) / 60:.0f} min; proposer tokens {tokens}"]
    return "\n".join(lines) + "\n"


def run(root: Path) -> int:
    rows = read_rows(runs_path(root))
    counted = [r for r in rows if not degraded(r)]
    (root / "report.md").write_text(
        f"counted rows: {len(counted)} of {len(rows)} (degraded rows excluded)\n\n" + q2(counted) + "\n" + health(rows),
        encoding="utf-8",
    )
    print(f"report written under {root}")
    return 0
