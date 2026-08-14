import httpx

from app.config import get_settings
from app.catalog.search.candidate import CandidateTrack


TOKEN_URL = "https://accounts.spotify.com/api/token"
API_BASE = "https://api.spotify.com/v1"
_TIMEOUT = 15.0
_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _client


_access_token: str | None = None


async def _request_token(client_id: str, client_secret: str) -> str:
    global _access_token
    response = await _get_client().post(
        TOKEN_URL,
        data={"grant_type": "client_credentials"},
        auth=(client_id, client_secret),
    )
    if response.status_code >= 400:
        print(f"[spotify-search] status {response.status_code} for token: {response.text[:200]}", flush=True)
    response.raise_for_status()
    access_token = response.json()["access_token"]
    _access_token = access_token
    return access_token


async def _ensure_token(client_id: str, client_secret: str) -> str:
    if _access_token:
        return _access_token
    return await _request_token(client_id, client_secret)


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _parse_track(track: dict) -> CandidateTrack:
    track_id = track.get("id")
    title = track.get("name", "")
    artists = track.get("artists", [])
    album = track.get("album") or {}
    images = album.get("images") or []
    external_urls = track.get("external_urls") or {}
    artist_names = ", ".join(a.get("name", "") for a in artists) if artists else "Unknown"
    artist_ids = [artist.get("id") for artist in artists if artist.get("id")]
    largest = max(images, key=lambda i: i.get("width") or 0) if images else None

    candidate = CandidateTrack(
        source="spotify",
        source_id=track_id or "",
        title=title,
        artist=artist_names,
        primary_artist=artists[0].get("name") if artists else None,
        album=album.get("name"),
        cover_url=largest.get("url") if largest else None,
        preview_url=track.get("preview_url"),
        external_url=external_urls.get("spotify", ""),
        duration_ms=track.get("duration_ms"),
        spotify_track_id=track_id or None,
        spotify_artist_ids=artist_ids,
        spotify_popularity=track.get("popularity"),
        release_date=album.get("release_date"),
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
        print(f"[spotify-search] status 401 for /search: refreshing token", flush=True)
        _access_token = None
        retry_token = await _ensure_token(client_id, client_secret)
        response = await _get_client().get(
            f"{API_BASE}/search",
            params=params,
            headers=_headers(retry_token),
        )
    if response.status_code >= 400:
        print(f"[spotify-search] status {response.status_code} for /search: {response.text[:200]}", flush=True)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Malformed Spotify search response: expected an object")
    tracks = payload.get("tracks")
    if not isinstance(tracks, dict):
        raise ValueError("Malformed Spotify search response: missing tracks object")
    items = tracks.get("items")
    if not isinstance(items, list):
        raise ValueError("Malformed Spotify search response: tracks.items must be a list")
    return [_parse_track(item) for item in items]
