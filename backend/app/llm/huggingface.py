from app.config import get_settings
from app.llm.openai_compatible import OpenAICompatibleProvider

HUGGINGFACE_BASE_URL = "https://router.huggingface.co/v1"


class HuggingFaceProvider(OpenAICompatibleProvider):
    """HuggingFace Inference Providers via the OpenAI-compatible router. Model
    strings carry a provider suffix, e.g. ``meta-llama/Llama-3.1-8B-Instruct:novita``."""

    def __init__(self):
        settings = get_settings()
        super().__init__(
            base_url=HUGGINGFACE_BASE_URL,
            api_key=settings.HUGGINGFACE_API_KEY,
            model=settings.HUGGINGFACE_MODEL,
        )
