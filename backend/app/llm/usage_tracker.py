"""Per-call token usage recorder for measurement scripts.

Pure side-effect module. Provider implementations call `record()` after each
successful response; standalone scripts call `start_phase()` to label which
flow the upcoming calls belong to (e.g. "profile_gen" vs "recommend").

Not thread-safe. Intended for single-loop measurement runs, not production.
"""

_current_phase: str = "unspecified"
_records: list[dict] = []


def start_phase(name: str) -> None:
    global _current_phase
    _current_phase = name


def record(usage: dict | None, model: str) -> None:
    if not usage:
        return
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    _records.append({
        "phase": _current_phase,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "model": model,
    })


def get_records() -> list[dict]:
    return list(_records)


def reset() -> None:
    global _current_phase
    _current_phase = "unspecified"
    _records.clear()
