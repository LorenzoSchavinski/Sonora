import logging

import httpx

from app.config import get_settings
from app.catalog.search.candidate import (
    CandidateTrack,
    MAX_DURATION_MILLISECONDS,
    MAX_POPULARITY,
    ProviderFieldError,
    provider_id,
    provider_id_list,
    provider_number,
    provider_text,
    provider_url,
)


logger = logging.getLogger(__name__)

TOKEN_URL = "https://accounts.spotify.com/api/token"
API_BASE = "https://api.spotify.com/v1"
_TIMEOUT = 15.0
_PROVIDER = "spotify"
_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _client


_access_token: str | None = None


def _field(field_name: str) -> str:
    return f"{_PROVIDER}.{field_name}"


async def _request_token(client_id: str, client_secret: str) -> str:
    global _access_token
    response = await _get_client().post(
        TOKEN_URL,
        data={"grant_type": "client_credentials"},
        auth=(client_id, client_secret),
    )
    if response.status_code >= 400:
        # Status only: the token endpoint's error body can echo credentials.
        logger.warning(
            "spotify token request failed with status %s", response.status_code
        )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise ProviderFieldError(_field("token.response"), "expected valid JSON") from exc
    if not isinstance(payload, dict):
        raise ProviderFieldError(_field("token.response"), "expected an object")
    access_token = provider_text(
        payload.get("access_token"), _field("token.access_token"), required=True
    )
    if access_token is None:
        raise ProviderFieldError(_field("token.access_token"), "must not be blank")
    _access_token = access_token
    return access_token


async def _ensure_token(client_id: str, client_secret: str) -> str:
    if _access_token:
        return _access_token
    return await _request_token(client_id, client_secret)


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _parse_track(track: dict) -> CandidateTrack:
    if not isinstance(track, dict):
        raise ProviderFieldError(_field("track"), "expected an object")
    track_id = provider_id(track.get("id"), _field("id"), required=True)
    title = provider_text(track.get("name"), _field("name"), required=True)

    artists = track.get("artists")
    if not isinstance(artists, list) or not artists:
        raise ProviderFieldError(_field("artists"), "expected a non-empty list")
    artist_names: list[str] = []
    for index, artist in enumerate(artists):
        if not isinstance(artist, dict):
            raise ProviderFieldError(
                _field(f"artists[{index}]"), "expected an object"
            )
        artist_name = provider_text(
            artist.get("name"), _field(f"artists[{index}].name"), required=True
        )
        if artist_name is not None:
            artist_names.append(artist_name)
    artist_ids = provider_id_list(
        [artist.get("id") for artist in artists], _field("artists.id")
    )
    artist_text = provider_text(
        ", ".join(artist_names), _field("artist"), required=True
    )

    album = track.get("album")
    if not isinstance(album, dict):
        raise ProviderFieldError(_field("album"), "expected an object")
    album_name = provider_text(album.get("name"), _field("album.name"), required=True)
    provider_id(album.get("id"), _field("album.id"))
    images = album.get("images")
    if images is None:
        images = []
    if not isinstance(images, list):
        raise ProviderFieldError(_field("album.images"), "expected a list")
    image_values: list[tuple[int, str]] = []
    for index, image in enumerate(images):
        if not isinstance(image, dict):
            raise ProviderFieldError(
                _field(f"album.images[{index}]"), "expected an object"
            )
        image_url = provider_url(
            image.get("url"), _field(f"album.images[{index}].url")
        )
        width = provider_number(
            image.get("width"),
            _field(f"album.images[{index}].width"),
            integer=True,
            maximum=100_000,
        )
        provider_number(
            image.get("height"),
            _field(f"album.images[{index}].height"),
            integer=True,
            maximum=100_000,
        )
        if image_url is not None:
            image_values.append((width or 0, image_url))

    external_urls = track.get("external_urls")
    if external_urls is None:
        external_urls = {}
    elif not isinstance(external_urls, dict):
        raise ProviderFieldError(_field("external_urls"), "expected an object")
    external_url = provider_url(
        external_urls.get("spotify"), _field("external_urls.spotify")
    )
    preview_url = provider_url(track.get("preview_url"), _field("preview_url"))
    duration_ms = provider_number(
        track.get("duration_ms"),
        _field("duration_ms"),
        integer=True,
        maximum=MAX_DURATION_MILLISECONDS,
    )
    popularity = provider_number(
        track.get("popularity"),
        _field("popularity"),
        integer=True,
        maximum=MAX_POPULARITY,
    )
    largest = max(image_values, default=None)

    candidate = CandidateTrack(
        source="spotify",
        source_id=track_id,
        title=title,
        artist=artist_text,
        primary_artist=artist_names[0],
        album=album_name,
        cover_url=largest[1] if largest else None,
        preview_url=preview_url,
        external_url=external_url,
        duration_ms=duration_ms,
        spotify_track_id=track_id or None,
        spotify_artist_ids=artist_ids,
        spotify_popularity=popularity,
        release_date=provider_text(
            album.get("release_date"), _field("album.release_date")
        ),
    )
    return candidate


async def search_spotify(query: str, limit: int = 10) -> list[CandidateTrack]:
    global _access_token
    settings = get_settings()
    client_id = settings.SPOTIFY_CLIENT_ID
    client_secret = settings.SPOTIFY_CLIENT_SECRET
    if not client_id or not client_secret:
        raise RuntimeError(
            "Spotify search requires SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET"
        )

    params = {"q": query, "type": "track", "limit": min(limit, 50)}

    token_used = await _ensure_token(client_id, client_secret)
    response = await _get_client().get(
        f"{API_BASE}/search",
        params=params,
        headers=_headers(token_used),
    )
    if response.status_code == 401:
        logger.debug("spotify /search answered 401; refreshing token")
        _access_token = None
        retry_token = await _ensure_token(client_id, client_secret)
        response = await _get_client().get(
            f"{API_BASE}/search",
            params=params,
            headers=_headers(retry_token),
        )
    if response.status_code >= 400:
        logger.warning(
            "spotify /search failed with status %s: %s",
            response.status_code,
            response.text[:200],
        )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise ProviderFieldError(_field("response"), "expected valid JSON") from exc
    if not isinstance(payload, dict):
        raise ProviderFieldError(_field("response"), "expected an object")
    tracks = payload.get("tracks")
    if not isinstance(tracks, dict):
        raise ProviderFieldError(_field("tracks"), "expected an object")
    items = tracks.get("items")
    if not isinstance(items, list):
        raise ProviderFieldError(_field("tracks.items"), "expected a list")
    return [_parse_track(item) for item in items]
