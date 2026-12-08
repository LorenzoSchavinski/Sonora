"""Apply owner verdicts from q3_review.md over judge verdicts and recompute the q3, q3b and q3c tables.

With no owner verdicts it must match each experiment's score_table.md and q3 pooled table.
"""
import json, sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from app.catalog.text_normalize import normalize_dedup_key

B = Path(__file__).resolve().parent
ARMS = ("normal", "no_metadata", "naive")
SLICES = {"q3": ("whole", "popular", "middle", "obscure"), "q3b": ("mid",), "q3c": ("mid",)}
CHECKABLE = {"correct", "wrong", "partly"}
OWNER = {"right": "correct", "wrong": "wrong", "partly": "partly", "unsure": "unverifiable"}
load = lambda p: [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
HEADER = ["slice", "arm", "claims/rep", "claims per artist", "wrong/checkable", "wrong+partly", "metadata-kind wrong",
          "memory-kind wrong", "hedged", "unverifiable", "empty genres", "copied from input tags"]


def owner_overrides():
    out = {}
    for line in (B / "q3_review.md").read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 7 or ":" not in cells[0] or not cells[0].startswith("q3"):
            continue
        v = cells[6].lower()
        if not v:
            continue
        if v not in OWNER:
            sys.exit(f"bad owner verdict {v!r} on {cells[0]}: use right / wrong / partly / unsure")
        out[cells[0]] = OWNER[v]
    return out


def rate(rows, kind=None):
    rows = [c for _, c in rows if kind in (None, c["kind"])]
    chk = [c for c in rows if c["final"] in CHECKABLE]
    wrong = sum(c["final"] == "wrong" for c in chk)
    return f"{wrong}/{len(chk)} ({wrong / len(chk):.0%})" if chk else "n/a"


def score(exp, overrides):
    d = B / exp
    claims = {c["id"]: c for c in load(d / "claims.jsonl")}
    for cid, c in claims.items():
        c["final"] = overrides.get(f"{exp}:{cid}", c["final"])
        if f"{exp}:{cid}" in overrides:
            c.pop("slice_final", None)
    occ = load(d / "claim_occurrences.jsonl")
    runs = {r["key"]: r for r in load(d / "runs.jsonl")}
    artists = {s: len({normalize_dedup_key(t["artist"]) for t in json.loads((d / f"tracks/{s}.json").read_text(encoding="utf-8"))}) for s in SLICES[exp]}
    cells = defaultdict(list)
    for o in occ:
        c = claims[o["claim"]]
        final = c.get("slice_final", {}).get(o["playlist"], c["final"])
        view = {**c, "final": final, "copied_from_input": final == "wrong" and c["attribute"] == "genre" and bool(c["auto"]),
                "copied_from_wrong_match": final == "wrong" and c.get("wrong_match_value", False)}
        cells[(o["playlist"], o["arm"])].append((o, view))
    lines = ["| " + " | ".join(HEADER) + " |", "|" + "---|" * 12]
    for s in SLICES[exp]:
        for a in ARMS:
            rows = cells[(s, a)]
            reps = [runs[f"{s}|{a}|{r}"] for r in (1, 2, 3)]
            chk = [c for _, c in rows if c["final"] in CHECKABLE]
            wp = sum(c["final"] in ("wrong", "partly") for c in chk)
            empty = sum(not (r["parsed"]["taste_features"].get("genres")) for r in reps)
            lines.append("| " + " | ".join(str(x) for x in (
                s, a, round(len(rows) / 3, 1), round(len(rows) / 3 / artists[s], 2), rate(rows),
                f"{wp / len(chk):.0%}" if chk else "n/a", rate(rows, "metadata"), rate(rows, "memory"),
                f"{sum(o['hedged'] for o, _ in rows) / len(rows):.0%}",
                sum(c["final"] == "unverifiable" for _, c in rows), f"{empty}/3",
                sum(c["copied_from_input"] for _, c in rows))) + " |")
    pooled = ["| arm | claims | wrong/checkable | wrong+partly | unverifiable |", "|---|---|---|---|---|"]
    for a in ARMS:
        rows = [r for (s, arm), rs in cells.items() if arm == a for r in rs]
        chk = [c for _, c in rows if c["final"] in CHECKABLE]
        wrong = sum(c["final"] == "wrong" for c in chk)
        wp = sum(c["final"] in ("wrong", "partly") for c in chk)
        pooled.append(f"| {a} | {len(rows)} | {wrong}/{len(chk)} ({wrong / len(chk):.1%}) | {wp}/{len(chk)} ({wp / len(chk):.0%}) | {sum(c['final'] == 'unverifiable' for _, c in rows)} |")
    if exp == "q3c":
        pooled.append("\ncopied from wrong matches: " + ", ".join(
            f"{a} {sum(c['copied_from_wrong_match'] for _, c in cells[('mid', a)])}" for a in ARMS))
    return lines, pooled


def main():
    overrides = owner_overrides()
    print(f"{len(overrides)} owner verdicts applied")
    for exp in ("q3", "q3b", "q3c"):
        lines, pooled = score(exp, overrides)
        print(f"\n## {exp}\n" + "\n".join(lines) + "\n\npooled over all inputs\n" + "\n".join(pooled))
        if not overrides:
            same = "\n".join(lines) + "\n" == (B / exp / "score_table.md").read_text(encoding="utf-8")
            print(f"\n{exp} per-arm table matches score_table.md: {same}")
            if exp == "q3":
                rep = (B / exp / "report.md").read_text(encoding="utf-8")
                report_rows = [l.strip("| ").split(" | ") for l in rep.splitlines()]
                ok = all(p.strip("| ").split(" | ") in report_rows for p in pooled[2:])
                print(f"q3 pooled matches report.md: {ok}")


main()
