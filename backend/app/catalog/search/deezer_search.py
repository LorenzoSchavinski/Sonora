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
        raise

    if not isinstance(data, dict):
        raise ValueError("Deezer response must be a dictionary")
    if "error" in data:
        raise ValueError(f"Deezer API error: {data['error']!r}")

    return [_parse(item) for item in data.get("data", []) if item.get("id")]


def _parse(item: dict) -> CandidateTrack:
    artist = item.get("artist") or {}
    album = item.get("album") or {}
    artist_name = artist.get("name", "")
    duration = item.get("duration")
    duration_ms = int(duration) * 1000 if isinstance(duration, (int, float)) else None
    return CandidateTrack(
        source="deezer",
        source_id=str(item["id"]),
        title=item.get("title", ""),
        artist=artist_name,
        primary_artist=artist_name,
        album=album.get("title"),
        cover_url=album.get("cover_xl") or album.get("cover_big") or album.get("cover"),
        preview_url=item.get("preview") or None,
        external_url=item.get("link", ""),
        duration_ms=duration_ms,
        deezer_track_id=str(item["id"]),
        deezer_artist_id=str(artist["id"]) if artist.get("id") is not None else None,
        deezer_album_id=str(album["id"]) if album.get("id") is not None else None,
    )
