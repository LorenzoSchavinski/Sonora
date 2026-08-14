import httpx

from app.catalog.search.candidate import CandidateTrack

ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
_TIMEOUT = 10.0
_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _client


async def search_itunes(query: str, limit: int = 10) -> list[CandidateTrack]:
    try:
        response = await _get_client().get(
            ITUNES_SEARCH_URL,
            params={
                "term": query,
                "media": "music",
                "entity": "song",
                "limit": limit,
            },
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        print(f"[itunes-search] {type(exc).__name__} for {query!r}", flush=True)
        raise

    return [
        _parse(item)
        for item in data.get("results", [])
        if item.get("kind") == "song"
    ]


def _parse(item: dict) -> CandidateTrack:
    artist_name = item.get("artistName", "")
    cover = item.get("artworkUrl100", "")
    if cover:
        cover = cover.replace("100x100bb", "600x600bb")
    preview = item.get("previewUrl")
    # iTunes serves DRM-protected previews as .p.m4a (audio/x-m4p); browsers can't play them.
    if preview and (".p.m4a" in preview or preview.endswith(".m4p")):
        preview = None
    return CandidateTrack(
        source="itunes",
        source_id=str(item["trackId"]),
        title=item.get("trackName", ""),
        artist=artist_name,
        primary_artist=artist_name,
        album=item.get("collectionName"),
        cover_url=cover or None,
        preview_url=preview,
        external_url=item.get("trackViewUrl", ""),
        duration_ms=item.get("trackTimeMillis"),
        itunes_broad_genre=item.get("primaryGenreName") or None,
        itunes_genres=item.get("genres") or [],
        release_date=item.get("releaseDate"),
    )
