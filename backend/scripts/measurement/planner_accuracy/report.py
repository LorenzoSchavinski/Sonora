"""report.md from the raw call log: overall pass rate against the fixed threshold,
per-action and per-flag accuracy, parse failures, every failing call, cost and time."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from scripts.measurement.shared.jsonl_log import read_rows
from scripts.measurement.planner_accuracy.cases import FLAG_NAMES, Case, load_cases
from scripts.measurement.planner_accuracy.rows import runs_path
from scripts.measurement.planner_accuracy.scoring import SIDE_CHECKS

# Q1 holds when at least this share of calls is fully correct.
PASS_THRESHOLD = 0.80
# Vercel AI Gateway list price of google/gemini-2.5-flash-lite, USD per million tokens.
_USD_PER_MTOK = {"prompt_tokens": 0.10, "completion_tokens": 0.40}


def _pct(hits: int, total: int) -> str:
    return f"{hits}/{total} ({hits / total:.0%})" if total else "n/a"


def _expected_text(case: Case) -> str:
    expected = case.expected
    parts = [f"action={expected.action or '(unchecked)'}"]
    if expected.flags is None:
        parts.append("flags=(unchecked)")
    else:
        parts += [f"{name}={json.dumps(value, ensure_ascii=False)}" for name, value in expected.flags.items()]
    if expected.track_feedback:
        parts.append(f"track_feedback={list(expected.track_feedback)}")
    if expected.confirms_pending:
        parts.append("confirms_pending=true")
    return ", ".join(parts)


def _got_text(parsed: dict) -> str:
    flags = parsed["flags"]
    parts = [f"action={parsed['action']}"]
    for name in FLAG_NAMES:
        value = flags[name]
        if value.get("values") if isinstance(value, dict) else value:
            parts.append(f"{name}={json.dumps(value, ensure_ascii=False)}")
    if parsed["track_feedback"]:
        parts.append(f"track_feedback={[tuple(f.values()) for f in parsed['track_feedback']]}")
    if parsed["confirms_pending"]:
        parts.append("confirms_pending=true")
    return ", ".join(parts)


def _failed_checks(checks: dict) -> list[str]:
    failed = ["action"] if checks["action"] is False else []
    failed += [name for name, ok in (checks["flags"] or {}).items() if not ok]
    return failed + [name for name in SIDE_CHECKS if not checks[name]]


def _labelled(case: Case, check: str) -> bool:
    """Whether the case labels this flag or side field active."""
    if check == "track_feedback":
        return bool(case.expected.track_feedback)
    if check == "confirms_pending":
        return case.expected.confirms_pending
    return check in (case.expected.flags or {})


def _case_counts(cases: list[Case]) -> list[str]:
    actions = Counter(case.expected.action or "(unchecked)" for case in cases)
    checks = Counter(name for case in cases for name in (*FLAG_NAMES, *SIDE_CHECKS) if _labelled(case, name))
    pt = sum(case.message_language == "pt-BR" for case in cases)
    return [
        f"{len(cases)} cases ({pt} pt-BR, {len(cases) - pt} English).",
        "",
        "| expected action | cases |",
        "|---|---|",
        *(f"| {action} | {count} |" for action, count in sorted(actions.items())),
        "",
        "| flag labelled active | cases |",
        "|---|---|",
        *(f"| {name} | {checks[name]} |" for name in (*FLAG_NAMES, *SIDE_CHECKS)),
    ]


def write_report(root: Path) -> int:
    rows = read_rows(runs_path(root))
    if not rows:
        print(f"no rows in {runs_path(root)}")
        return 1
    cases = {case.id: case for case in load_cases()}
    parsed_rows = [row for row in rows if row["parse_error"] is None]
    total, fully = len(rows), sum(row["passed"] for row in rows)
    rate = fully / total
    reps = max(row["rep"] for row in rows)

    action_hits: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    got_actions: dict[str, Counter] = defaultdict(Counter)
    for row in rows:
        expected = cases[row["case_id"]].expected.action
        if expected is None:
            continue
        action_hits[expected][1] += 1
        if row["parse_error"] is None:
            action_hits[expected][0] += row["checks"]["action"]
            got_actions[expected][row["parsed"]["action"]] += 1
        else:
            got_actions[expected]["(parse error)"] += 1

    # Labelled-active calls must carry the right values; unlabelled ones must stay off.
    check_hits: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for row in parsed_rows:
        case, checks = cases[row["case_id"]], row["checks"]
        verdicts = {**(checks["flags"] or {}), **{name: checks[name] for name in SIDE_CHECKS}}
        for name, ok in verdicts.items():
            slot = 0 if _labelled(case, name) else 2
            check_hits[name][slot] += ok
            check_hits[name][slot + 1] += 1

    per_case = defaultdict(lambda: [0, 0])
    for row in rows:
        per_case[row["case_id"]][0] += row["passed"]
        per_case[row["case_id"]][1] += 1

    latencies = sorted(row["latency_ms"] for row in rows)
    tokens = Counter()
    for row in rows:
        tokens.update(row["usage"] or {})
    cost = sum(tokens[name] * price / 1_000_000 for name, price in _USD_PER_MTOK.items())
    planners = sorted({row["planner"] for row in rows})

    lines = [
        "# Q1: planner action and flag accuracy",
        "",
        f"Planner as configured: {', '.join(planners)}. One primary call per row, no retry or fallback;",
        "a parse failure counts as a failed call.",
        "",
        "## Cases",
        "",
        *_case_counts(list(cases.values())),
        "",
        "## Result",
        "",
        f"- calls: {total} ({len(cases)} cases x {reps} reps planned = {len(cases) * reps})",
        f"- fully correct: {_pct(fully, total)}; threshold {PASS_THRESHOLD:.0%}: "
        f"**{'PASS' if rate >= PASS_THRESHOLD else 'FAIL'}**",
        f"- parse failures: {_pct(total - len(parsed_rows), total)}",
        "",
        "## Per action (all calls with a checked action)",
        "",
        "| expected | correct | got |",
        "|---|---|---|",
        *(
            f"| {action} | {_pct(*action_hits[action])} | "
            f"{', '.join(f'{got} {n}' for got, n in got_actions[action].most_common())} |"
            for action in sorted(action_hits)
        ),
        "",
        "## Per flag (parsed calls with checked flags)",
        "",
        "| check | labelled active: correct | labelled inactive: stayed off |",
        "|---|---|---|",
        *(
            f"| {name} | {_pct(*check_hits[name][:2])} | {_pct(*check_hits[name][2:])} |"
            for name in (*FLAG_NAMES, *SIDE_CHECKS)
        ),
        "",
        "## Per case",
        "",
        "| case | fully correct |",
        "|---|---|",
        *(f"| {case_id} | {_pct(*per_case[case_id])} |" for case_id in cases if case_id in per_case),
        "",
        "## Failures",
        "",
    ]
    for row in rows:
        if row["passed"]:
            continue
        case = cases[row["case_id"]]
        got = f"parse error: {row['parse_error']}" if row["parse_error"] else _got_text(row["parsed"])
        failed = "parse" if row["parse_error"] else ", ".join(_failed_checks(row["checks"]))
        lines += [
            f"- **{case.id}** rep{row['rep']} `{case.message}` (failed: {failed})",
            f"  - expected: {_expected_text(case)}",
            f"  - got: {got}",
        ]
    if fully == total:
        lines.append("none")
    lines += [
        "",
        "## Cost and time",
        "",
        f"- latency per call: p50 {latencies[len(latencies) // 2] / 1000:.2f}s, "
        f"max {latencies[-1] / 1000:.2f}s, total {sum(latencies) / 1000:.0f}s",
        f"- tokens: {tokens['prompt_tokens']} prompt, {tokens['completion_tokens']} completion",
        f"- estimated cost: ${cost:.4f} at ${_USD_PER_MTOK['prompt_tokens']}/M prompt, "
        f"${_USD_PER_MTOK['completion_tokens']}/M completion",
        "",
    ]
    out = root / "report.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"fully correct {_pct(fully, total)} vs {PASS_THRESHOLD:.0%} -> {out}")
    return 0
