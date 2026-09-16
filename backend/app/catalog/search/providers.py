from app.config import get_settings

KNOWN_PROVIDERS = ("deezer", "itunes", "youtube", "spotify")


def enabled_providers() -> list[str]:
    """CATALOG_PROVIDERS in configured order; unknown names are dropped."""
    raw = get_settings().CATALOG_PROVIDERS or ""
    return [
        provider
        for provider in (part.strip().lower() for part in raw.split(","))
        if provider in KNOWN_PROVIDERS
    ]
