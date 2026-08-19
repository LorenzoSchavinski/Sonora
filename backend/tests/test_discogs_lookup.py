"""Discogs artist-level lookup (§5.1/§5.3 background): profile bio + members
parsing, bbcode-ish markup stripping and truncation, artist-not-found, and
the disabled-without-token guard. HTTP is faked at `_get_json`; no live
Discogs calls are made or testable in this environment.
"""
from app.catalog import discogs_lookup


class _Settings:
    def __init__(self, token: str = "tok"):
        self.DISCOGS_TOKEN = token


async def test_artist_info_returns_profile_and_members(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())
    calls = []

    async def fake_get_json(path, token, *, params=None):
        calls.append((path, params))
        if path == "/database/search":
            return {"results": [{"id": 42}]}
        assert path == "/artists/42"
        return {
            "profile": "A band featuring [a=John Doe:1] and [a=Jane Roe:2].",
            "members": [
                {"name": "John Doe", "active": True},
                {"name": "Jane Roe", "active": False},
            ],
        }

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    result = await discogs_lookup.artist_info("Some Band")

    assert result == {
        "profile": "A band featuring John Doe and Jane Roe.",
        "members": ["John Doe", "Jane Roe"],
    }
    assert calls[0][0] == "/database/search"
    assert calls[0][1]["type"] == "artist"
    assert calls[1][0] == "/artists/42"


async def test_profile_strips_url_wrappers_and_bare_reference_ids(monkeypatch):
    # Reproduces markup seen in live Discogs data (Radiohead's profile):
    # a [url=...]display text[/url] link and a bare [r=id] release ref with
    # no display name at all.
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())

    async def fake_get_json(path, token, *, params=None):
        if path == "/database/search":
            return {"results": [{"id": 1}]}
        return {
            "profile": (
                'From the [url=http://www.discogs.com/x/master/1]True Stories'
                '[/url] album.\r\nDid not release a single until 1992\'s "[r=767600]".'
            )
        }

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    result = await discogs_lookup.artist_info("Some Band")
    assert result is not None
    assert "[url=" not in result["profile"] and "[/url]" not in result["profile"]
    assert "[r=" not in result["profile"] and "767600" not in result["profile"]
    assert "From the True Stories album." in result["profile"]
    assert "\r\n" not in result["profile"]


async def test_profile_strips_bare_id_refs_without_equals(monkeypatch):
    # Discogs bbcode also uses a no-equals bare-id form like "[a123456]" or
    # "[r767600]" (tag letter directly followed by digits) — same principle
    # as the "[r=767600]" case: a bare id has nothing worth keeping.
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())

    async def fake_get_json(path, token, *, params=None):
        if path == "/database/search":
            return {"results": [{"id": 1}]}
        return {
            "profile": 'Appeared on "[r767600]" alongside [a123456] members.'
        }

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    result = await discogs_lookup.artist_info("Some Band")
    assert result is not None
    assert "[r767600]" not in result["profile"] and "767600" not in result["profile"]
    assert "[a123456]" not in result["profile"] and "123456" not in result["profile"]
    assert result["profile"] == 'Appeared on "" alongside members.'


async def test_artist_info_none_when_artist_not_found(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())

    async def fake_get_json(path, token, *, params=None):
        return {"results": []}

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    assert await discogs_lookup.artist_info("Nobody") is None


async def test_artist_info_solo_artist_has_no_members(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())

    async def fake_get_json(path, token, *, params=None):
        if path == "/database/search":
            return {"results": [{"id": 7}]}
        return {"profile": "A solo artist."}  # no "members" key at all

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    result = await discogs_lookup.artist_info("Solo Artist")
    assert result == {"profile": "A solo artist.", "members": []}


async def test_artist_info_none_when_neither_profile_nor_members(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())

    async def fake_get_json(path, token, *, params=None):
        if path == "/database/search":
            return {"results": [{"id": 7}]}
        return {}

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    assert await discogs_lookup.artist_info("Empty") is None


async def test_artist_info_disabled_without_token(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings(token=""))
    assert await discogs_lookup.artist_info("Anyone") is None


async def test_profile_is_truncated_at_a_word_boundary(monkeypatch):
    monkeypatch.setattr(discogs_lookup, "get_settings", lambda: _Settings())
    long_text = "word " * 200  # well past _PROFILE_MAX_CHARS

    async def fake_get_json(path, token, *, params=None):
        if path == "/database/search":
            return {"results": [{"id": 1}]}
        return {"profile": long_text}

    monkeypatch.setattr(discogs_lookup, "_get_json", fake_get_json)

    result = await discogs_lookup.artist_info("Long")
    assert result is not None
    assert len(result["profile"]) <= discogs_lookup._PROFILE_MAX_CHARS + 1
    assert result["profile"].endswith("…")
