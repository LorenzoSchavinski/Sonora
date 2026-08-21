"""The nuance grid: prompts.json's cases plus the `expect` grammar documented
inside that file, evaluated against a PlanDecision.

prompts.json is the source of truth for the prompt list (spec §15); every
consumer loads it through here instead of re-typing the cases.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any

from app.services.planner import PlanDecision, PlanFlags, ScopedValues

_PROMPTS_FILE = Path(__file__).with_name("prompts.json")
_EXPECT_KEYS = frozenset({"action", "no_flags", "flags"})


class GridError(ValueError):
    """prompts.json asks for something this module cannot evaluate: an unknown
    expect key, an unknown matcher, or a flag path that does not exist. Raised
    instead of counting as a failing case — a typo in the data file must never
    read as a model that got the answer wrong, nor as one that got it right."""


@dataclass(frozen=True)
class Case:
    tag: str
    prompt: str
    expect: dict
    # "grid" is the nuance grid (regression gate + the campaign's profile
    # cohorts); "contradictory" is the §15 contradictory-intent cohort's set.
    group: str = "grid"


def load_cases() -> list[Case]:
    data = json.loads(_PROMPTS_FILE.read_text(encoding="utf-8"))
    return [
        Case(c["tag"], c["prompt"], c["expect"], c.get("group", "grid"))
        for c in data["cases"]
    ]


def _contains(value: list[str] | str | None, needle: str) -> bool:
    """Substring match over a list of strings, or over a scalar flag such as
    `more_by_artist`, which is `str | None` rather than a list. An unset scalar
    never matches."""
    items = [value] if isinstance(value, str) else (value or [])
    return any(needle.lower() in item.lower() for item in items)


def _contains_any(value: list[str], needles: list[str]) -> bool:
    return any(_contains(value, needle) for needle in needles)


def _contains_title(value: list[dict], needle: str) -> bool:
    return any(needle.lower() in item["title"].lower() for item in value)


def _empty(value: list, expected: bool) -> bool:
    return (not value) == expected


def _equals(value: Any, expected: Any) -> bool:
    return value == expected


_MATCHERS: dict[str, Callable[[Any, Any], bool]] = {
    "contains": _contains,
    "contains_any": _contains_any,
    "contains_title": _contains_title,
    "empty": _empty,
    "equals": _equals,
}


def _resolve(flags: PlanFlags, path: str) -> Any:
    """Follow a dotted path into the flags, e.g. `genres_wanted.values`."""
    value: Any = flags
    for part in path.split("."):
        if not is_dataclass(value) or part not in {f.name for f in fields(value)}:
            raise GridError(f"unknown flag path {path!r}: nothing named {part!r}")
        value = getattr(value, part)
    return value


def _active_flags(flags: PlanFlags) -> list[str]:
    """Names of the flags that fired. Derived from the dataclass rather than
    listed, so a tenth flag is covered the day it is added."""
    active = []
    for field in fields(flags):
        value = getattr(flags, field.name)
        if isinstance(value, ScopedValues):
            value = value.values
        if value:
            active.append(field.name)
    return active


def mismatches(decision: PlanDecision, expect: dict) -> list[str]:
    """Every way `decision` fails `expect`; an empty list means it passed."""
    if "any_of" in expect:
        alternatives = expect["any_of"]
        if set(expect) != {"any_of"} or not isinstance(alternatives, list) or not alternatives:
            raise GridError("'any_of' must be the only expect key, holding a non-empty list")
        # Every alternative is evaluated even once one has passed, so validate()
        # still reaches a typo hiding in the branch a given decision never takes.
        results = [mismatches(decision, block) for block in alternatives]
        if any(not problems for problems in results):
            return []
        return [
            f"alternative {i}: {problem}"
            for i, problems in enumerate(results, start=1)
            for problem in problems
        ]
    unknown = sorted(set(expect) - _EXPECT_KEYS)
    if unknown:
        raise GridError(f"unknown expect key(s) {unknown}, expected {sorted(_EXPECT_KEYS)}")
    if "action" not in expect:
        raise GridError("expect block has no 'action'")

    problems = []
    if decision.action != expect["action"]:
        problems.append(f"action {decision.action!r}, expected {expect['action']!r}")
    if expect.get("no_flags"):
        active = _active_flags(decision.flags)
        if active:
            problems.append(f"expected no active flags, got {active}")
    for path, matchers in expect.get("flags", {}).items():
        value = _resolve(decision.flags, path)
        for name, argument in matchers.items():
            matcher = _MATCHERS.get(name)
            if matcher is None:
                raise GridError(
                    f"unknown matcher {name!r} at {path!r}, "
                    f"expected one of {sorted(_MATCHERS)}"
                )
            if not matcher(value, argument):
                problems.append(f"{path}: {name}={argument!r} unsatisfied by {value!r}")
    return problems


def validate(cases: Iterable[Case]) -> None:
    """Raise GridError for a malformed expect block before any provider call is
    spent on the run. Evaluating against an empty decision exercises the keys,
    the flag paths and the matcher names; whether it passes is irrelevant."""
    for case in cases:
        mismatches(PlanDecision(), case.expect)
