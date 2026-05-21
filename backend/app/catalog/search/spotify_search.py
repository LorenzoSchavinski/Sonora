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


async def _ensure_token(client_id: str, client_secret: str) -> None:
    global _access_token
    if _access_token:
        return
    response = await _get_client().post(
        TOKEN_URL,
        data={"grant_type": "client_credentials"},
        auth=(client_id, client_secret),
    )
    if response.status_code >= 400:
        print(f"[spotify-search] status {response.status_code} for token: {response.text[:200]}", flush=True)
    response.raise_for_status()
    _access_token = response.json()["access_token"]


def _headers() -> dict:
    return {"Authorization": f"Bearer {_access_token}"}


def _parse_track(track: dict) -> CandidateTrack:
    album = track.get("album", {})
    images = album.get("images", [])
    artists = track.get("artists", [])

    artist_names = ", ".join(a["name"] for a in artists) if artists else "Unknown"
    artist_ids = [a["id"] for a in artists if a.get("id")]
    track_id = track.get("id") or ""
    largest = max(images, key=lambda i: i.get("width") or 0) if images else None

    return CandidateTrack(
        source="spotify",
        source_id=track_id,
        title=track["name"],
        artist=artist_names,
        album=album.get("name"),
        cover_url=largest["url"] if largest else None,
        preview_url=track.get("preview_url"),
        external_url=track.get("external_urls", {}).get("spotify"),
        duration_ms=track.get("duration_ms"),
        spotify_track_id=track_id or None,
        spotify_artist_ids=artist_ids,
        spotify_popularity=track.get("popularity"),
        release_date=album.get("release_date"),
    )


async def search_spotify(query: str, limit: int = 10) -> list[CandidateTrack]:
    global _access_token
    settings = get_settings()
    client_id = settings.SPOTIFY_CLIENT_ID
    client_secret = settings.SPOTIFY_CLIENT_SECRET
    if not client_id:
        return []

    params = {"q": query, "type": "track", "limit": min(limit, 50)}

    await _ensure_token(client_id, client_secret)
    response = await _get_client().get(
        f"{API_BASE}/search",
        params=params,
        headers=_headers(),
    )
    if response.status_code == 401:
        print(f"[spotify-search] status 401 for /search: refreshing token", flush=True)
        _access_token = None
        await _ensure_token(client_id, client_secret)
        response = await _get_client().get(
            f"{API_BASE}/search",
            params=params,
            headers=_headers(),
        )
    if response.status_code >= 400:
        print(f"[spotify-search] status {response.status_code} for /search: {response.text[:200]}", flush=True)
    response.raise_for_status()
    tracks = response.json().get("tracks", {}).get("items", [])
    return [_parse_track(t) for t in tracks]
