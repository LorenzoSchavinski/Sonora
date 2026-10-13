from app.config import ReasoningEffort, get_settings
from app.llm.openai_compatible import OpenAICompatibleProvider

GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class GroqProvider(OpenAICompatibleProvider):
    """Groq Cloud LLM provider. Uses OpenAI-compatible API."""

    def __init__(self, model: str, reasoning_effort: ReasoningEffort | None = None):
        api_key = get_settings().GROQ_API_KEY
        if not api_key:
            raise ValueError("GROQ_API_KEY not configured")
        super().__init__(
            base_url=GROQ_BASE_URL,
            api_key=api_key,
            model=model,
            reasoning_effort=reasoning_effort,
        )
