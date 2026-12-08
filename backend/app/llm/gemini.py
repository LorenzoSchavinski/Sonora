from app.config import ReasoningEffort, get_settings
from app.llm.openai_compatible import OpenAICompatibleProvider

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


class GeminiProvider(OpenAICompatibleProvider):
    """Google AI Studio LLM provider via its OpenAI-compatible endpoint."""

    def __init__(self, model: str, reasoning_effort: ReasoningEffort | None = None):
        api_key = get_settings().GOOGLE_AI_STUDIO_API_KEY
        if not api_key:
            raise ValueError("GOOGLE_AI_STUDIO_API_KEY not configured")
        super().__init__(
            base_url=GEMINI_BASE_URL,
            api_key=api_key,
            model=model,
            reasoning_effort=reasoning_effort,
        )
