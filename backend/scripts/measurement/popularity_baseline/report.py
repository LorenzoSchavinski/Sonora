"""Q5 report.md: popularity of Sonora's delivered artists against the LLM alone."""
from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from collections import Counter
from pathlib import Path
from statistics import median

from scripts.measurement.catalog_resolution.report import degraded
from scripts.measurement.popularity_baseline.popularity import name_key, reference_artists
from scripts.measurement.shared.jsonl_log import read_rows

TOP_DECILE = 90.0


def midpoint_percentile(value: int, reference: list[int]) -> float:
    """Tied values share the rank halfway between their positions."""
    return 100 * (bisect_left(reference, value) + bisect_right(reference, value)) / 2 / len(reference)


def _side(tracks_by_rep: dict[int, list[str]], cache: dict, reference: list[int]) -> tuple[list[str], dict]:
    pooled: list[float] = []
    unresolved_pooled: list[str] = []
    lines = []
    for rep, artists in sorted(tracks_by_rep.items()):
        listeners = [cache.get(name_key(a), {}).get("listeners") for a in artists]
        unresolved = [a for a, n in zip(artists, listeners) if n is None]
        pcts = [midpoint_percentile(n, reference) for n in listeners if n is not None]
        pooled += pcts
        unresolved_pooled += unresolved
        lines.append((rep, len(artists), median(pcts), sum(p >= TOP_DECILE for p in pcts) / len(pcts), len(unresolved)))
    summary = {"median": median(pooled), "top10": sum(p >= TOP_DECILE for p in pooled) / len(pooled),
               "n": len(pooled), "unresolved": unresolved_pooled}
    return lines, summary


def q5(sonora: list[dict], llm: list[dict], cache: dict) -> str:
    reference = sorted(
        n for a in reference_artists()
        if (n := cache.get("mbid:" + a["id"], {}).get("listeners")) is not None
    )
    sonora_by_rep: dict[int, list[str]] = {}
    for row in sonora:
        sonora_by_rep.setdefault(row["rep"], []).extend(d["artist"] for d in row["delivered"])
    llm_by_rep: dict[int, list[str]] = {}
    for row in llm:
        llm_by_rep.setdefault(row["rep"], []).extend(t["artist"] for t in row["tracks"] if t["artist"])
    lines = [
        "# Q5 popularity: Sonora vs LLM alone",
        "",
        f"reference: {len(reference)} of {len(reference_artists())} reference artists have Last.fm listeners; "
        "percentile = midpoint rank of the track's artist listeners in that distribution. Per track, repeats count.",
        f"LLM-only rows: {len(llm)}, short answers: {sum(1 for r in llm if len(r['tracks']) != r['count'])}, "
        f"errors: {Counter(r['error'] for r in llm if r['error'])}",
        "",
        "| side | rep | tracks | median percentile | share in top 10% | artists unknown to Last.fm |",
        "|---|---|---|---|---|---|",
    ]
    summaries = {}
    for name, by_rep in (("sonora", sonora_by_rep), ("llm_only", llm_by_rep)):
        rep_lines, summaries[name] = _side(by_rep, cache, reference)
        lines += [f"| {name} | {rep} | {n} | {med:.1f} | {top:.1%} | {unres} |" for rep, n, med, top, unres in rep_lines]
    lines += ["", "| side | pooled median | pooled top 10% | resolved tracks | unknown artists |", "|---|---|---|---|---|"]
    for name, s in summaries.items():
        lines.append(f"| {name} | {s['median']:.1f} | {s['top10']:.1%} | {s['n']} | {len(s['unresolved'])} |")
    for name, s in summaries.items():
        lines += ["", f"unknown to Last.fm ({name}): {sorted(Counter(s['unresolved']).items())}"]
    return "\n".join(lines) + "\n"


def run(root: Path, runs: Path) -> int:
    counted = [r for r in read_rows(runs) if not degraded(r)]
    keys = {(r["request_id"], r["rep"]) for r in counted}
    llm_path = root / "llm_only.jsonl"
    cache_path = root / "listeners.json"
    if llm_path.exists() and cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        (root / "report.md").write_text(q5(counted, [r for r in read_rows(llm_path) if (r["request_id"], r["rep"]) in keys], cache), encoding="utf-8")
    print(f"report written under {root}")
    return 0
