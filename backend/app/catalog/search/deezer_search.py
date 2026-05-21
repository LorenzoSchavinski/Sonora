import httpx

from app.catalog.search.candidate import CandidateTrack

DEEZER_SEARCH_URL = "https://api.deezer.com/search"
_TIMEOUT = 10.0
_client: httpx.AsyncClient | None = None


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
        data = response.json()
    except httpx.HTTPError as exc:
        print(f"[deezer-search] http error for {query!r}: {type(exc).__name__}: {exc}", flush=True)
        return []

    items = data.get("data") or []
    if not items:
        return []
    return [_parse(item) for item in items if isinstance(item, dict)]


def _parse(item: dict) -> CandidateTrack:
    artist = item.get("artist") or {}
    album = item.get("album") or {}
    track_id = str(item["id"])
    artist_id = artist.get("id")
    album_id = album.get("id")
    duration = item.get("duration")
    return CandidateTrack(
        source="deezer",
        source_id=track_id,
        title=item.get("title", ""),
        artist=artist.get("name", ""),
        album=album.get("title"),
        cover_url=album.get("cover_xl") or album.get("cover_big"),
        preview_url=item.get("preview"),
        external_url=item.get("link"),
        duration_ms=duration * 1000 if isinstance(duration, int) else None,
        deezer_track_id=track_id,
        deezer_artist_id=str(artist_id) if artist_id is not None else None,
        deezer_album_id=str(album_id) if album_id is not None else None,
    )
