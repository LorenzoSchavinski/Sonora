"""The labelled planner cases and the prompt each one sends, built the way the route builds it."""
from __future__ import annotations

import json
from dataclasses import dataclass, fields
from pathlib import Path

from app.llm.base import LLMMessage
from app.llm.prompts.planner_prompt import build_planner_prompt
from app.models.feedback import SENTIMENTS
from app.services.memory_service import RecentRecommendation
from app.services.planner import ACTIONS, PlanFlags
from app.services.track_feedback import recent_labels

CASES_PATH = Path(__file__).with_name("cases.json")
FLAG_NAMES = tuple(field.name for field in fields(PlanFlags))
MESSAGE_LANGUAGES = ("pt-BR", "en")


@dataclass(frozen=True)
class Expected:
    """None for action or flags means unchecked: production overrides that part."""
    action: str | None
    flags: dict | None
    track_feedback: tuple[tuple[str, str, str], ...]
    confirms_pending: bool


@dataclass(frozen=True)
class Case:
    id: str
    message: str
    message_language: str
    # The profile language the prompt is built for, not the message's.
    language: str
    display_text: str
    recent_messages: tuple[tuple[str, str], ...]
    # Recommended (artist, title) pairs per earlier reply, oldest reply first.
    recent_replies: tuple[tuple[tuple[str, str], ...], ...]
    pending_terms: tuple[str, ...]
    expected: Expected

    def prompt(self) -> list[LLMMessage]:
        # recent_labels reads the newest-first pool memory_service returns.
        oldest_first = [
            RecentRecommendation(id=0, artist=artist, title=title, message_id=reply)
            for reply, tracks in enumerate(self.recent_replies)
            for artist, title in tracks
        ]
        return build_planner_prompt(
            self.message,
            list(self.recent_messages),
            self.display_text,
            recent_labels(list(reversed(oldest_first))),
            self.language,
            self.pending_terms,
        )


def _expected(case_id: str, raw: dict) -> Expected:
    action = raw["action"]
    if action is not None and action not in ACTIONS:
        raise ValueError(f"{case_id}: unknown action {action!r}")
    flags = raw.get("flags", {})
    if flags is not None and (unknown := set(flags) - set(FLAG_NAMES)):
        raise ValueError(f"{case_id}: unknown flags {sorted(unknown)}")
    feedback = tuple(
        (entry["artist"], entry["title"], entry["sentiment"])
        for entry in raw.get("track_feedback", [])
    )
    if any(sentiment not in SENTIMENTS for _, _, sentiment in feedback):
        raise ValueError(f"{case_id}: unknown track_feedback sentiment")
    return Expected(action, flags, feedback, raw.get("confirms_pending", False))


def load_cases(path: Path = CASES_PATH) -> list[Case]:
    data = json.loads(path.read_text(encoding="utf-8"))
    profiles = data["profiles"]
    cases = [
        Case(
            id=raw["id"],
            message=raw["message"],
            message_language=raw["lang"],
            language=profiles[raw["profile"]]["language"],
            display_text="\n".join(
                filter(None, [profiles[raw["profile"]]["display_text"], raw.get("avoid")])
            ),
            recent_messages=tuple(tuple(turn) for turn in raw.get("recent_messages", [])),
            recent_replies=tuple(
                tuple(tuple(track) for track in reply) for reply in raw.get("recent_replies", [])
            ),
            pending_terms=tuple(raw.get("pending_terms", [])),
            expected=_expected(raw["id"], raw["expect"]),
        )
        for raw in data["cases"]
    ]
    ids = [case.id for case in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate case ids")
    if unknown := {case.message_language for case in cases} - set(MESSAGE_LANGUAGES):
        raise ValueError(f"unknown case lang {sorted(unknown)}")
    return cases
