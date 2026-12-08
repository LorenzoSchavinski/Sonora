"""The three prompt arms: production, production without enrichment, and a naive prompt."""
from __future__ import annotations

from functools import cache
from typing import Literal, get_args

from app.llm.base import LLMMessage
from app.llm.prompts.profile_prompt import build_playlist_profile_prompt
from app.llm.prompts.taste_vocab import GENRES_CSV, INSTRUMENTS_CSV
from app.services.playlist_import_service import format_tracks_for_prompt

Arm = Literal["normal", "no_metadata", "naive"]
ARMS: tuple[Arm, ...] = get_args(Arm)

# Exact production sentences that tie the lists to bracketed metadata, reworded for no_metadata.
RELAXATIONS: tuple[tuple[str, str], ...] = (
    (
        "- genres: terms clearly represented by 2+ tracks through [genres: ...] or [tags: ...]; "
        "an empty list is better than a guess.",
        "- genres: terms clearly represented by 2+ tracks, judged from your own knowledge of the "
        "artists and songs; an empty list is better than a guess.",
    ),
    (
        "- instruments: [instruments: ...] fields and clearly evident instrumentation on 2+ tracks.",
        "- instruments: clearly evident instrumentation on 2+ tracks, judged from your own knowledge "
        "of the artists and songs.",
    ),
)

# Same JSON contract and vocabularies, with no grounding, anti-invention or scene rules.
NAIVE_SYSTEM_PROMPT = f"""You are a music curator. The user's playlist is in the next message inside <playlist_content>, one line per track as "Title" — Artist [Album]. Write a music taste profile of this listener as JSON with these fields:
- profile_text: a detailed third-person description of the listener's taste, in English.
- display_text: a short English summary of the profile, up to 20 lines separated by \n.
- taste_features: an object with
  - recommendation_brief: 2-3 sentences describing this taste for a music recommender.
  - genres: up to 12 terms from GENRES.
  - instruments: up to 10 terms from INSTRUMENTS.
  - artists_core: the artists central to this taste.
  - avoid: [].

GENRES: {GENRES_CSV}

INSTRUMENTS: {INSTRUMENTS_CSV}"""


class PromptDrift(RuntimeError):
    """A relaxation no longer matches the production prompt exactly once."""


@cache
def relaxed_system_text() -> str:
    text = build_playlist_profile_prompt("")[0].content
    for old, new in RELAXATIONS:
        count = text.count(old)
        if count != 1:
            raise PromptDrift(f"no_metadata expects {old!r} once in the production prompt, found {count}")
        text = text.replace(old, new)
    return text


def build_messages(arm: Arm, tracks: list[dict]) -> list[LLMMessage]:
    if arm == "normal":
        return build_playlist_profile_prompt(format_tracks_for_prompt(tracks))
    bare = [{"title": t["title"], "artist": t["artist"], "album": t.get("album")} for t in tracks]
    messages = build_playlist_profile_prompt(format_tracks_for_prompt(bare))
    system = relaxed_system_text() if arm == "no_metadata" else NAIVE_SYSTEM_PROMPT
    return [LLMMessage(role="system", content=system), *messages[1:]]
