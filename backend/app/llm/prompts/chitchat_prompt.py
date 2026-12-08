from collections.abc import Sequence

from app.llm.base import LLMMessage
from app.llm.prompts.language import language_name
from app.llm.prompts.listener_text import defuse

# Responder chitchat mode: plain-text reply, no retrieval, no schema. The
# prompt is English; the reply is written in the profile's language.

_VERDICT_WORDS = {"positive": "liked", "negative": "disliked"}


def _system_prompt(language: str) -> str:
    return f"""You are Sonora, a music recommendation assistant, replying to a message that is NOT a music request (greeting, thanks, small talk, off-topic question, or a reaction to earlier tracks).

RULES:
- Write the message in {language}, 1-2 short sentences, warm and plain.
- Name a track or artist only if it appears in <profile_summary>, <recent_conversation>, <recorded_verdicts> or <user_message>; never invent tracks, artists or facts.
- <profile_summary> is the English version of the taste summary the listener sees. Use it as context when they ask about their taste; never claim anything about their taste beyond it.
- <recent_conversation> holds the last turns of this chat, oldest first; "assistant" lines are your earlier replies. It is context only: answer <user_message>.
- <recorded_verdicts> lists the track reactions saved this turn. Acknowledge exactly those, naming each track as listed; with no such block, nothing was saved, so never say a reaction was recorded.
- If it reports a reaction as not recorded, say briefly you could not match it to a recent recommendation and ask which track they meant.
- If asked for something outside your scope, say briefly that you recommend music from the user's taste and invite a music request.
- Plain text only. No JSON, no markdown, no lists."""


def build_chitchat_prompt(
    user_message: str,
    recent_messages: list[tuple[str, str]],
    language: str = "en",
    *,
    verdicts: Sequence[tuple[str, str, str]] = (),
    unmatched: int = 0,
    profile_summary: str = "",
) -> list[LLMMessage]:
    """Chitchat messages. `recent_messages` is (role, content) pairs, oldest
    first; `verdicts` is the (artist, title, sentiment) reactions saved this turn."""
    parts: list[str] = []
    if profile_summary.strip():
        parts.append(
            f"<profile_summary>\n{defuse(profile_summary.strip())}\n</profile_summary>"
        )
    transcript = "\n".join(
        f"{role}: {defuse(content)}" for role, content in recent_messages if content
    )
    if transcript:
        parts.append(f"<recent_conversation>\n{transcript}\n</recent_conversation>")
    if verdicts or unmatched:
        lines = [
            f"{_VERDICT_WORDS[sentiment]}: {defuse(artist)} — {defuse(title)}"
            for artist, title, sentiment in verdicts
        ]
        if unmatched:
            lines.append(
                f"not recorded: {unmatched} reaction(s) matched no recent recommendation"
            )
        joined = "\n".join(lines)
        parts.append(f"<recorded_verdicts>\n{joined}\n</recorded_verdicts>")
    parts.append(f"<user_message>\n{defuse(user_message)}\n</user_message>")
    return [
        LLMMessage(role="system", content=_system_prompt(language_name(language))),
        LLMMessage(role="user", content="\n\n".join(parts)),
    ]
