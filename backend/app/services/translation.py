"""DeepL line translation for the profile summary the user reads."""
import logging

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

API_URL = "https://api-free.deepl.com/v2/translate"
_TIMEOUT = 10.0
# Profile language codes as DeepL spells its targets.
_TARGET_LANG = {"en": "EN-US", "pt-BR": "PT-BR"}

_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _client


async def translate_lines(lines: list[str], target: str) -> list[str] | None:
    """The lines in the target profile language, one request, same order and
    count. None when DeepL is unconfigured, did not answer, or miscounted."""
    if not lines:
        return []
    api_key = get_settings().DEEPL_API_KEY.strip()
    if not api_key:
        logger.warning("DeepL translation skipped: no api key")
        return None
    try:
        response = await _get_client().post(
            API_URL,
            data={"text": lines, "target_lang": _TARGET_LANG[target]},
            headers={"Authorization": f"DeepL-Auth-Key {api_key}"},
        )
        response.raise_for_status()
        translated = [item["text"] for item in response.json()["translations"]]
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logger.warning("DeepL translation failed: %s (status=%s)", type(exc).__name__, status)
        return None
    if len(translated) != len(lines):
        logger.warning("DeepL answered %d lines for %d", len(translated), len(lines))
        return None
    return translated
