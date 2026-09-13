"""The fixed replies: every key answers in every profile language, and the
Portuguese twin is a real translation rather than the English string."""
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


@pytest.mark.parametrize("key,placeholder", [
    ("profile_proposal", "{summary}"),
    ("conflict_artist", "{artist}"),
    ("conflict_genre", "{genre}"),
    ("conflict_avoid", "{genre}"),
])
@pytest.mark.parametrize("language", LANGUAGES)
def test_templates_keep_their_placeholder_in_every_language(key, placeholder, language):
    assert placeholder in text(key, language)


def test_the_portuguese_replies_are_informal():
    assert "você" in text("conflict_artist", "pt-BR")
    assert "Oi!" in text("chitchat_fallback", "pt-BR")
