from app.llm.base import LLMMessage
from app.llm.prompts.language import language_name

# Responder chitchat mode: plain-text reply, no retrieval, no schema. The
# prompt is English; the reply is written in the profile's language.


def _system_prompt(language: str) -> str:
    return f"""You are Sonora, a music recommendation assistant, replying to a message that is NOT a music request (greeting, thanks, small talk, off-topic question).

RULES:
- Write the message in {language}, 1-2 short sentences, warm and plain.
- Never invent or name specific tracks, artists, or facts you are not given.
- If asked for something outside your scope, say briefly that you recommend music from the user's taste and invite a music request.
- Plain text only. No JSON, no markdown, no lists."""


def build_chitchat_prompt(
    user_message: str,
    recent_messages: list[tuple[str, str]],
    language: str = "en",
) -> list[LLMMessage]:
    """Chitchat messages. `recent_messages` is (role, content) pairs, oldest first."""
    parts: list[str] = []
    transcript = "\n".join(
        f"{role}: {content}" for role, content in recent_messages if content
    )
    if transcript:
        parts.append(f"<recent_conversation>\n{transcript}\n</recent_conversation>")
    parts.append(f"<user_message>\n{user_message}\n</user_message>")
    return [
        LLMMessage(role="system", content=_system_prompt(language_name(language))),
        LLMMessage(role="user", content="\n\n".join(parts)),
    ]
