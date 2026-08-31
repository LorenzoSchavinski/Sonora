import asyncio
import threading

from ytmusicapi import YTMusic

from app.catalog.search.candidate import (
    CandidateTrack,
    MAX_DURATION_SECONDS,
    ProviderFieldError,
    provider_id,
    provider_number,
    provider_text,
    provider_url,
)

_ytmusic = YTMusic()
_TIMEOUT = 10.0
_MAX_WORKERS = 4
_PROVIDER = "youtube"
_worker_semaphore = threading.BoundedSemaphore(_MAX_WORKERS)
_active_workers_lock = threading.Lock()
_active_workers = 0


def _field(field_name: str) -> str:
    return f"{_PROVIDER}.{field_name}"


def _worker_finished() -> None:
    global _active_workers
    with _active_workers_lock:
        _active_workers -= 1
    _worker_semaphore.release()


def _run_search(query: str, limit: int) -> object:
    try:
        return _ytmusic.search(query, filter="songs", limit=limit)
    finally:
        _worker_finished()


def _consume_worker_exception(task: asyncio.Task[object]) -> None:
    if not task.cancelled():
        task.exception()


async def _acquire_worker() -> None:
    while not _worker_semaphore.acquire(blocking=False):
        await asyncio.sleep(0.001)


async def search_youtube(query: str, limit: int = 10) -> list[CandidateTrack]:
    global _active_workers
    await asyncio.wait_for(_acquire_worker(), timeout=_TIMEOUT)
    with _active_workers_lock:
        _active_workers += 1
    worker = asyncio.create_task(asyncio.to_thread(_run_search, query, limit))
    worker.add_done_callback(_consume_worker_exception)
    results = await asyncio.wait_for(asyncio.shield(worker), timeout=_TIMEOUT)
    if not isinstance(results, list):
        raise ProviderFieldError(_field("results"), "expected a list")
    return [_parse(item) for item in results[:limit]]


def _parse(item: dict) -> CandidateTrack:
    if not isinstance(item, dict):
        raise ProviderFieldError(_field("item"), "expected an object")

    video_id = provider_id(item.get("videoId"), _field("videoId"))
    title = provider_text(item.get("title"), _field("title"), required=True)

    artists = item.get("artists")
    if not isinstance(artists, list) or len(artists) == 0:
        raise ProviderFieldError(_field("artists"), "expected a non-empty list")
    if not isinstance(artists[0], dict):
        raise ProviderFieldError(_field("artists[]"), "expected an object")
    artist = artists[0]
    artist_name = provider_text(
        artist.get("name"), _field("artists[].name"), required=True
    )
    artist_id = provider_id(artist.get("id"), _field("artists[].id"))
    for artist_value in artists[1:]:
        if not isinstance(artist_value, dict):
            raise ProviderFieldError(_field("artists[]"), "expected an object")
        provider_text(
            artist_value.get("name"), _field("artists[].name"), required=True
        )
        provider_id(artist_value.get("id"), _field("artists[].id"))

    album_value = item.get("album")
    if album_value is not None and not isinstance(album_value, dict):
        raise ProviderFieldError(_field("album"), "expected an object")
    album = album_value
    album_name = (
        provider_text(album.get("name"), _field("album.name"))
        if album is not None
        else None
    )
    album_id = (
        provider_id(album.get("id"), _field("album.id"))
        if album is not None
        else None
    )

    thumbnails_value = item.get("thumbnails")
    if thumbnails_value is not None and not isinstance(thumbnails_value, list):
        raise ProviderFieldError(_field("thumbnails"), "expected a list")
    thumbnails = thumbnails_value if thumbnails_value is not None else []
    thumb = None
    for index, thumbnail in enumerate(thumbnails):
        if not isinstance(thumbnail, dict):
            raise ProviderFieldError(_field("thumbnails[]"), "expected an object")
        thumbnail_url = provider_url(
            thumbnail.get("url"), _field("thumbnails[].url")
        )
        if index == len(thumbnails) - 1:
            thumb = thumbnail_url
    duration = provider_number(
        item.get("duration_seconds"),
        _field("duration_seconds"),
        maximum=MAX_DURATION_SECONDS,
    )

    return CandidateTrack(
        source="youtube",
        source_id=video_id,
        title=title,
        artist=artist_name,
        album=album_name,
        cover_url=thumb,
        preview_url=None,
        external_url=(
            provider_url(
                f"https://music.youtube.com/watch?v={video_id}",
                _field("external_url"),
            )
            if video_id is not None
            else None
        ),
        duration_ms=int(duration * 1000) if duration is not None else None,
        youtube_video_id=video_id,
        youtube_artist_id=artist_id,
        youtube_album_id=album_id,
    )
