import asyncio

from ytmusicapi import YTMusic

from app.catalog.search.candidate import CandidateTrack

_ytmusic = YTMusic()


async def search_youtube(query: str, limit: int = 10) -> list[CandidateTrack]:
    try:
        results = await asyncio.to_thread(
            _ytmusic.search, query, filter="songs", limit=limit
        )
    except Exception:
        return []

    tracks = []
    for item in results:
        track = _parse(item)
        if track:
            tracks.append(track)
    return tracks[:limit]


def _parse(item: dict) -> CandidateTrack | None:
    video_id = item.get("videoId")
    if not video_id:
        return None

    artists = item.get("artists") or []
    artist_name = artists[0]["name"] if artists and artists[0].get("name") else "Unknown"
    artist_id = artists[0].get("id") if artists else None

    album_info = item.get("album")
    if isinstance(album_info, dict):
        album = album_info.get("name")
        album_id = album_info.get("id")
    else:
        album = None
        album_id = None

    thumbnails = item.get("thumbnails") or []
    cover_url = thumbnails[-1].get("url") if thumbnails else None

    duration_seconds = item.get("duration_seconds")
    duration_ms = duration_seconds * 1000 if duration_seconds else None

    return CandidateTrack(
        source="youtube",
        source_id=video_id,
        title=item.get("title", ""),
        artist=artist_name,
        album=album,
        cover_url=cover_url,
        preview_url=None,
        external_url=f"https://music.youtube.com/watch?v={video_id}",
        duration_ms=duration_ms,
        youtube_video_id=video_id,
        youtube_artist_id=artist_id,
        youtube_album_id=album_id,
    )
