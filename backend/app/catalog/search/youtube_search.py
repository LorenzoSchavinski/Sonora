import asyncio

from ytmusicapi import YTMusic

from app.catalog.search.candidate import CandidateTrack

_ytmusic = YTMusic()
_TIMEOUT = 10.0


async def search_youtube(query: str, limit: int = 10) -> list[CandidateTrack]:
    results = await asyncio.wait_for(
        asyncio.to_thread(_ytmusic.search, query, filter="songs", limit=limit),
        timeout=_TIMEOUT,
    )
    return [_parse(item) for item in results][:limit]


def _parse(item: dict) -> CandidateTrack:
    video_id = item.get("videoId")
    title = item.get("title", "")
    artists = item.get("artists", [])
    artist = artists[0] if artists else {}
    artist_name = artist.get("name", "")
    album = item.get("album") or {}
    thumbnails = item.get("thumbnails") or []
    duration_seconds = item.get("duration_seconds")
    duration_ms = duration_seconds * 1000 if duration_seconds is not None else None

    return CandidateTrack(
        source="youtube",
        source_id=video_id,
        title=title,
        artist=artist_name,
        primary_artist=artist_name,
        album=album.get("name"),
        cover_url=thumbnails[-1].get("url") if thumbnails else None,
        preview_url=None,
        external_url=f"https://music.youtube.com/watch?v={video_id}",
        duration_ms=duration_ms,
        youtube_video_id=video_id,
        youtube_artist_id=artist.get("id"),
        youtube_album_id=album.get("id"),
    )
