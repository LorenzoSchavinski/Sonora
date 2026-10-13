from app.config import ReasoningEffort, get_settings
from app.llm.openai_compatible import OpenAICompatibleProvider

VERCEL_BASE_URL = "https://ai-gateway.vercel.sh/v1"


class VercelProvider(OpenAICompatibleProvider):
    """Vercel AI Gateway provider via its OpenAI-compatible endpoint."""

    def __init__(self, model: str, reasoning_effort: ReasoningEffort | None = None):
        api_key = get_settings().AI_GATEWAY_API_KEY
        if not api_key:
            raise ValueError("AI_GATEWAY_API_KEY not configured")
        if not model:
            raise ValueError("VercelProvider requires a non-empty model")
        super().__init__(
            base_url=VERCEL_BASE_URL,
            api_key=api_key,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    def _request_options(self, *, temperature: float, max_tokens: int) -> dict[str, object]:
        if self._model_name == "openai/gpt-5-nano":
            return {
                "max_tokens": max_tokens,
                "extra_body": {"reasoning": {"effort": "minimal"}},
            }
        if self._model_name.startswith("google/gemini-2.5-flash"):
            return {
                "max_tokens": max_tokens,
                "extra_body": {
                    "providerOptions": {
                        "google": {"thinkingConfig": {"thinkingBudget": 0, "includeThoughts": False}}
                    }
                },
            }
        return super()._request_options(temperature=temperature, max_tokens=max_tokens)
