import logging

import httpx

from app.catalog.search.candidate import (
    CandidateTrack,
    MAX_DURATION_SECONDS,
    ProviderFieldError,
    provider_id,
    provider_number,
    provider_text,
    provider_url,
)

logger = logging.getLogger(__name__)

DEEZER_SEARCH_URL = "https://api.deezer.com/search"
_TIMEOUT = 10.0
_PROVIDER = "deezer"
_client: httpx.AsyncClient | None = None


def _field(field_name: str) -> str:
    return f"{_PROVIDER}.{field_name}"


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers={"Accept-Language": "en-US,en;q=0.9"},
        )
    return _client


async def search_deezer(query: str, limit: int = 10) -> list[CandidateTrack]:
    try:
        response = await _get_client().get(
            DEEZER_SEARCH_URL,
            params={"q": query, "limit": limit},
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning(
            "deezer search failed for %r: %s: %s", query, type(exc).__name__, exc
        )
        raise

    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderFieldError(_field("response"), "expected valid JSON") from exc
    if not isinstance(data, dict):
        raise ProviderFieldError(_field("response"), "expected an object")
    if "error" in data:
        raise ProviderFieldError(_field("error"), "provider returned an error")

    items = data.get("data")
    if not isinstance(items, list):
        raise ProviderFieldError(_field("data"), "expected a list")
    return [_parse(item) for item in items]


def _parse(item: dict) -> CandidateTrack:
    if not isinstance(item, dict):
        raise ProviderFieldError(_field("item"), "expected an object")
    source_id = provider_id(item.get("id"), _field("id"), required=True)
    artist = item.get("artist")
    album = item.get("album")
    if not isinstance(artist, dict):
        raise ProviderFieldError(_field("artist"), "expected an object")
    if album is not None and not isinstance(album, dict):
        raise ProviderFieldError(_field("album"), "expected an object")
    artist_name = provider_text(
        artist.get("name"), _field("artist.name"), required=True
    )
    title = provider_text(item.get("title"), _field("title"), required=True)
    duration = provider_number(
        item.get("duration"),
        _field("duration"),
        integer=True,
        maximum=MAX_DURATION_SECONDS,
    )
    duration_ms = int(duration * 1000) if duration is not None else None
    cover_url = None
    if album:
        for field_name in ("cover_xl", "cover_big", "cover"):
            if field_name not in album:
                continue
            cover_url = provider_url(
                album[field_name], _field(f"album.{field_name}")
            )
            if cover_url is not None:
                break
    return CandidateTrack(
        source="deezer",
        source_id=source_id,
        title=title,
        artist=artist_name,
        primary_artist=artist_name,
        album=provider_text(album.get("title"), _field("album.title")) if album else None,
        cover_url=cover_url,
        preview_url=provider_url(item.get("preview"), _field("preview")),
        external_url=provider_url(item.get("link"), _field("link")),
        duration_ms=duration_ms,
        deezer_track_id=source_id,
        deezer_artist_id=provider_id(artist.get("id"), _field("artist.id")),
        deezer_album_id=(
            provider_id(album.get("id"), _field("album.id")) if album else None
        ),
    )
