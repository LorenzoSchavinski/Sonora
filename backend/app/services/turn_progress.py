"""The public step each chat's running turn is on, read by the progress poll.
Process-local and lost on restart, so it assumes a single uvicorn worker."""

# Telemetry stages the listener sees, by public step; every other stage is hidden.
_PUBLIC_STEPS = {
    "planner": "understanding",
    "proposer": "searching",
    "more_by_retrieval": "searching",
    "verification": "searching",
    "enrichment": "searching",
    "seen_filter": "searching",
    "gates": "searching",
    "ranker": "searching",
    "responder": "writing",
}

_steps: dict[tuple[int, int], str] = {}


def advance(profile_id: int, conversation_id: int, stage: str) -> None:
    step = _PUBLIC_STEPS.get(stage)
    if step is not None:
        _steps[(profile_id, conversation_id)] = step


def current(profile_id: int, conversation_id: int) -> str | None:
    return _steps.get((profile_id, conversation_id))


def end(profile_id: int, conversation_id: int) -> None:
    _steps.pop((profile_id, conversation_id), None)
