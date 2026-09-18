"""The fixed replies: every key answers in every profile language, and the
Portuguese twin is a real translation rather than the English string."""
from string import Formatter

import pytest

from app.models.profile import LANGUAGES
from app.services import reply_text
from app.services.reply_text import text


@pytest.mark.parametrize("key", sorted(reply_text._REPLIES))
def test_every_key_has_a_distinct_reply_per_language(key):
    replies = {language: text(key, language) for language in LANGUAGES}

    assert set(reply_text._REPLIES[key]) == set(LANGUAGES)
    assert all(replies.values())
    assert len(set(replies.values())) == len(LANGUAGES)


@pytest.mark.parametrize("key", sorted(reply_text._REPLIES))
def test_templates_keep_their_placeholders_in_every_language(key):
    def placeholders(language):
        parsed = Formatter().parse(text(key, language))
        return frozenset(name for _, name, _, _ in parsed if name is not None)

    assert len({placeholders(language) for language in LANGUAGES}) == 1


def test_the_portuguese_replies_are_informal():
    assert "você" in text("conflict_artist", "pt-BR")
    assert "Oi!" in text("chitchat_fallback", "pt-BR")
