from app.config import get_settings
from app.llm.openai_compatible import OpenAICompatibleProvider

NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"


class NvidiaProvider(OpenAICompatibleProvider):
    """NVIDIA NIM LLM provider (Kimi-K2 Instruct by default). Uses OpenAI-compatible API."""

    def __init__(self):
        settings = get_settings()
        super().__init__(
            base_url=NVIDIA_BASE_URL,
            api_key=settings.NVIDIA_API_KEY,
            model=settings.NVIDIA_MODEL,
        )
