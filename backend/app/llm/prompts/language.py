_NAMES = {"en": "English", "pt-BR": "Brazilian Portuguese"}


def language_name(language: str) -> str:
    """How prompts spell a profile language code."""
    return _NAMES[language]
