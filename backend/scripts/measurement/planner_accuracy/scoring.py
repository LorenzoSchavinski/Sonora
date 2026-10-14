"""Per-check verdicts of one planner decision against its case's labels."""
from __future__ import annotations

from app.catalog.text_normalize import normalize_dedup_key
from app.services.constraints.countries import to_alpha2
from app.services.planner import PlanDecision, ScopedValues
from scripts.measurement.planner_accuracy.cases import FLAG_NAMES, Expected

SIDE_CHECKS = ("track_feedback", "confirms_pending")


def _key(text: str) -> str:
    # Spaces dropped too, so "hip hop" and "hip-hop" compare equal.
    return normalize_dedup_key(text).replace(" ", "")


def _keys(values: list[str]) -> set[str]:
    return {_key(value) for value in values}


def _active(value: object) -> bool:
    return bool(value.values) if isinstance(value, ScopedValues) else bool(value)


def _flag_ok(name: str, got: object, expected: object) -> bool:
    """An unlabelled flag must stay inactive; a labelled one must carry the labelled values."""
    if expected is None:
        return not _active(got)
    match name:
        case "similar_to_artists" | "exclude_artists" | "exclude_genres":
            return _keys(got) == _keys(expected)
        case "similar_to_songs":
            return {(_key(s["artist"]), _key(s["title"])) for s in got} == {
                (_key(s["artist"]), _key(s["title"])) for s in expected
            }
        case "more_by_artist":
            return got is not None and _key(got) == _key(expected)
        case "genres_wanted":
            return _keys(got.values) == _keys(expected["values"]) and got.exclusive == expected["exclusive"]
        case "countries":
            # Alpha-2 labels, matched the way the constraint builder resolves countries.
            return {to_alpha2(value) for value in got.values} == set(expected["values"]) and (
                got.exclusive == expected["exclusive"]
            )
        case "wants_novelty" | "wants_fresh":
            return got is expected
    raise ValueError(f"unscored flag {name!r}")


def score(decision: PlanDecision, expected: Expected) -> dict:
    """Each verdict is True or False; None marks a part the case leaves unchecked."""
    feedback = {(_key(f.artist), _key(f.title), f.sentiment) for f in decision.track_feedback}
    return {
        "action": None if expected.action is None else decision.action == expected.action,
        "flags": None if expected.flags is None else {
            name: _flag_ok(name, getattr(decision.flags, name), expected.flags.get(name))
            for name in FLAG_NAMES
        },
        "track_feedback": feedback == {(_key(a), _key(t), s) for a, t, s in expected.track_feedback},
        "confirms_pending": decision.confirms_pending is expected.confirms_pending,
    }


def passed(checks: dict) -> bool:
    flags = checks["flags"] or {}
    return checks["action"] is not False and all(flags.values()) and all(
        checks[name] for name in SIDE_CHECKS
    )
