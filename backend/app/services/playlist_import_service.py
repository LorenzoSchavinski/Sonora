import asyncio
import logging
import re
from collections import Counter
from typing import Awaitable, Callable
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx

from app.catalog import enrichment_cascade
from app.catalog.enrichment_signal import has_enough_genre_signal
from app.catalog.text_normalize import track_key

logger = logging.getLogger(__name__)

# Told (completed, total) after each track's enrichment.
Progress = Callable[[int, int], Awaitable[None]]

_PLAYLIST_ENRICH_CONCURRENCY = 8

# Every source caps at 100 tracks.
_MAX_TRACKS = 100

# Redirect chains are walked hop by hop so each hop is host-checked first.
_MAX_REDIRECT_HOPS = 5

# Deezer pages at 100 tracks, so a normal import needs at most two pages.
_MAX_DEEZER_PAGES = 10


class PlaylistImportError(Exception):
    """User-facing import failure; `user_message` is what the API returns."""

    user_message = "Could not load that playlist."


class PlaylistProviderError(PlaylistImportError):
    """A provider failed or returned an unusable playlist response."""

    user_message = "Could not load that playlist. Try again in a moment."


class UnsupportedPlaylistUrl(PlaylistImportError):
    user_message = (
        "Unrecognized URL. Use a public playlist link from Spotify, YouTube Music, or Deezer."
    )


class DeezerPaginationUrlNotAllowed(PlaylistProviderError):
    """The provider returned a pagination URL outside its API boundary."""


class PlaylistNotFound(PlaylistImportError):
    user_message = "Playlist not found. Check that the link points to an existing public playlist."


class PlaylistPrivate(PlaylistImportError):
    user_message = "That playlist is private. Make it public and try again."


class PlaylistIdUnparseable(PlaylistImportError):
    user_message = "Could not find a playlist ID in that URL."


_SOURCE_HOSTS: dict[str, frozenset[str]] = {
    "spotify": frozenset({"open.spotify.com", "www.spotify.com", "spotify.com"}),
    "youtube": frozenset({"music.youtube.com", "www.youtube.com", "youtube.com"}),
    "deezer": frozenset({"deezer.com", "www.deezer.com", "link.deezer.com"}),
}

# Same shape _DEEZER_CANONICAL_RE accepts, including the optional locale segment.
_DEEZER_PATH = re.compile(r"^/(?:[a-z]{2}/)?playlist")
_DEEZER_API_HOST = "api.deezer.com"


def _detect_source(url: str) -> str | None:
    """Detect playlist source from URL. Exact hostname match, not substring:
    `https://link.deezer.com@evil/x` would otherwise read as Deezer."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return None
    host = parsed.hostname or ""
    path = parsed.path
    if host in _SOURCE_HOSTS["spotify"] and path.startswith("/playlist"):
        return "spotify"
    if host in _SOURCE_HOSTS["youtube"] and ("list=" in parsed.query or path.startswith("/playlist")):
        return "youtube"
    if host in _SOURCE_HOSTS["deezer"] and (_DEEZER_PATH.match(path) or host == "link.deezer.com"):
        return "deezer"
    return None


def _extract_youtube_playlist_id(url: str) -> str | None:
    """Extract playlist ID from YouTube Music URL."""
    match = re.search(r'list=([a-zA-Z0-9_-]+)', url)
    return match.group(1) if match else None


def _extract_spotify_playlist_id(url: str) -> str | None:
    """Extract playlist ID from Spotify URL."""
    match = re.search(r'/playlist/([a-zA-Z0-9]+)', url)
    return match.group(1) if match else None


_DEEZER_CANONICAL_RE = re.compile(
    r'^https?://(?:www\.)?deezer\.com/(?:[a-z]{2}/)?playlist/(\d+)'
)


def _extract_deezer_playlist_id(url: str) -> str | None:
    """Extract numeric playlist ID from a canonical Deezer URL; short links
    are already resolved upstream."""
    match = _DEEZER_CANONICAL_RE.match(url.strip())
    return match.group(1) if match else None


def _validate_deezer_pagination_url(url: object, playlist_id: str) -> str:
    if not isinstance(url, str):
        raise DeezerPaginationUrlNotAllowed()
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != _DEEZER_API_HOST
        or parsed.path != f"/playlist/{playlist_id}/tracks"
    ):
        raise DeezerPaginationUrlNotAllowed()
    return url


def _raise_deezer_error(error: object) -> None:
    if not isinstance(error, dict):
        raise PlaylistProviderError("deezer playlist response had a malformed error")

    error_type = error.get("type")
    message = error.get("message")
    code = error.get("code")
    if not isinstance(error_type, str) or not isinstance(message, str) or not isinstance(code, int):
        raise PlaylistProviderError("deezer playlist response had a malformed error")

    normalized_message = message.casefold()
    if (
        "private" in normalized_message
        or "not public" in normalized_message
        or "permission denied" in normalized_message
        or "must be logged in" in normalized_message
    ):
        raise PlaylistPrivate()
    if (
        "not found" in normalized_message
        or "does not exist" in normalized_message
        or normalized_message in {"invalid id", "invalid playlist id"}
    ):
        raise PlaylistNotFound()
    raise PlaylistProviderError("deezer playlist provider returned an error")


async def _fetch_spotify_tracks(url: str) -> tuple[list[dict], bool]:
    """Fetch tracks from a public Spotify playlist via the embed page."""
    import json

    playlist_id = _extract_spotify_playlist_id(url)
    if not playlist_id:
        raise PlaylistIdUnparseable()

    embed_url = f"https://open.spotify.com/embed/playlist/{playlist_id}"
    # Hop-by-hop, each host-checked before its request: auto-following would
    # GET whatever the chain names.
    async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
        headers = {"User-Agent": "Mozilla/5.0"}
        for _ in range(_MAX_REDIRECT_HOPS):
            if urlparse(embed_url).hostname not in _SOURCE_HOSTS["spotify"]:
                raise UnsupportedPlaylistUrl()
            resp = await client.get(embed_url, headers=headers)
            if not resp.is_redirect:
                break
            embed_url = urljoin(embed_url, resp.headers["location"])
        else:
            raise UnsupportedPlaylistUrl()
        if resp.status_code == 404:
            raise PlaylistNotFound()
        resp.raise_for_status()
        html = resp.text

    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html,
        re.DOTALL,
    )
    if not match:
        # A private or deleted playlist renders an embed page with no payload.
        raise PlaylistPrivate()

    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise PlaylistProviderError("spotify playlist response was not valid JSON") from exc

    if not isinstance(data, dict):
        raise PlaylistProviderError("spotify playlist response was not an object")
    props = data.get("props")
    page_props = props.get("pageProps") if isinstance(props, dict) else None
    state = page_props.get("state") if isinstance(page_props, dict) else None
    state_data = state.get("data") if isinstance(state, dict) else None
    entity = state_data.get("entity") if isinstance(state_data, dict) else None
    track_list = entity.get("trackList") if isinstance(entity, dict) else None
    if not isinstance(track_list, list):
        raise PlaylistProviderError("spotify playlist response had no track list")
    truncated = len(track_list) > _MAX_TRACKS

    tracks: list[dict] = []
    for t in track_list[:_MAX_TRACKS]:
        if not isinstance(t, dict):
            raise PlaylistProviderError("spotify playlist track was not an object")
        title_value = t.get("title")
        if title_value is not None and not isinstance(title_value, str):
            raise PlaylistProviderError("spotify playlist track title was not text")
        title = (title_value or "").strip()
        artists = t.get("artists")
        if artists is None:
            artists = []
        if not isinstance(artists, list):
            raise PlaylistProviderError("spotify playlist artists were not a list")
        artist = "Unknown"
        if artists:
            if not isinstance(artists[0], dict):
                raise PlaylistProviderError("spotify playlist artist was not an object")
            artist_value = artists[0].get("name")
            if artist_value is not None and not isinstance(artist_value, str):
                raise PlaylistProviderError("spotify playlist artist name was not text")
            artist = (artist_value or "Unknown").strip()
        else:
            subtitle = t.get("subtitle")
            if subtitle:
                if not isinstance(subtitle, str):
                    raise PlaylistProviderError("spotify playlist subtitle was not text")
                artist = subtitle.strip()
        if title:
            tracks.append({"title": title, "artist": artist})
    return tracks, truncated


async def _resolve_deezer_short_link(client: httpx.AsyncClient, url: str) -> str:
    """Walk a link.deezer.com redirect chain to the canonical deezer.com URL,
    host-checking each hop before its request."""
    headers = {"User-Agent": "Mozilla/5.0"}
    for _ in range(_MAX_REDIRECT_HOPS):
        host = urlparse(url).hostname
        if host not in _SOURCE_HOSTS["deezer"]:
            raise UnsupportedPlaylistUrl()
        # link.deezer.com detects as "deezer" but is the hop still to follow.
        if host != "link.deezer.com" and _detect_source(url) == "deezer":
            return url
        resp = await client.get(url, headers=headers)
        # With follow_redirects=False httpx treats a 3xx as an error, so only
        # the terminal response goes through raise_for_status.
        if not resp.is_redirect:
            resp.raise_for_status()
            break
        url = urljoin(url, resp.headers["location"])

    if urlparse(url).hostname == "link.deezer.com":
        # Short links can also land on a page carrying `dest` in the query.
        dest = parse_qs(urlparse(url).query).get("dest")
        if dest:
            url = unquote(dest[0])
    if _detect_source(url) != "deezer":
        raise UnsupportedPlaylistUrl()
    return url


async def _fetch_deezer_tracks(url: str) -> tuple[list[dict], bool]:
    """Fetch tracks from a public Deezer playlist via the public API."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=15.0) as client:
        if urlparse(url).hostname == "link.deezer.com":
            url = await _resolve_deezer_short_link(client, url)

        playlist_id = _extract_deezer_playlist_id(url)
        if not playlist_id:
            raise PlaylistIdUnparseable()

        tracks: list[dict] = []
        api_url = f"https://api.deezer.com/playlist/{playlist_id}/tracks?index=0&limit=100"
        visited_urls: set[str] = set()
        pages_fetched = 0
        # One page past the cap: the only way to tell a full page from a whole playlist.
        while api_url and len(tracks) <= _MAX_TRACKS:
            if pages_fetched >= _MAX_DEEZER_PAGES:
                raise PlaylistProviderError("deezer playlist pagination exceeded page limit")
            api_url = _validate_deezer_pagination_url(api_url, playlist_id)
            if api_url in visited_urls:
                raise PlaylistProviderError("deezer playlist pagination cycle detected")
            visited_urls.add(api_url)
            pages_fetched += 1
            resp = await client.get(api_url)
            resp.raise_for_status()
            try:
                data = resp.json()
            except ValueError as exc:
                raise PlaylistProviderError("deezer playlist response was not valid JSON") from exc
            if not isinstance(data, dict):
                raise PlaylistProviderError("deezer playlist response was not an object")
            if "error" in data:
                # Deezer answers failures with a 200 carrying an error payload.
                _raise_deezer_error(data["error"])
            page_tracks = data.get("data")
            if not isinstance(page_tracks, list):
                raise PlaylistProviderError("deezer playlist response had no track list")
            for t in page_tracks:
                if not isinstance(t, dict):
                    raise PlaylistProviderError("deezer playlist track was not an object")
                title_value = t.get("title")
                if title_value is not None and not isinstance(title_value, str):
                    raise PlaylistProviderError("deezer playlist track title was not text")
                title = (title_value or "").strip()
                artist_obj = t.get("artist")
                if artist_obj is None:
                    artist_obj = {}
                if not isinstance(artist_obj, dict):
                    raise PlaylistProviderError("deezer playlist artist was not an object")
                artist_value = artist_obj.get("name")
                if artist_value is not None and not isinstance(artist_value, str):
                    raise PlaylistProviderError("deezer playlist artist name was not text")
                artist = (artist_value or "").strip()
                album_obj = t.get("album")
                if album_obj is None:
                    album_obj = {}
                if not isinstance(album_obj, dict):
                    raise PlaylistProviderError("deezer playlist album was not an object")
                album_value = album_obj.get("title")
                if album_value is not None and not isinstance(album_value, str):
                    raise PlaylistProviderError("deezer playlist album title was not text")
                album = (album_value or "").strip() or None
                album_id = album_obj.get("id")
                if title and artist:
                    track_dict: dict = {"title": title, "artist": artist, "album": album}
                    if album_id is not None:
                        track_dict["deezer_album_id"] = str(album_id)
                    tracks.append(track_dict)
            next_url = data.get("next")
            if next_url is None:
                api_url = ""
            else:
                api_url = _validate_deezer_pagination_url(next_url, playlist_id)
                if api_url in visited_urls:
                    raise PlaylistProviderError("deezer playlist pagination cycle detected")
    truncated = len(tracks) > _MAX_TRACKS
    return tracks[:_MAX_TRACKS], truncated


async def _fetch_youtube_tracks(url: str) -> tuple[list[dict], bool]:
    """Fetch tracks from a public YouTube Music playlist."""
    from ytmusicapi import YTMusic

    playlist_id = _extract_youtube_playlist_id(url)
    if not playlist_id:
        raise PlaylistIdUnparseable()

    def _fetch():
        yt = YTMusic()
        # One past the cap: the only way to tell a full page from a whole playlist.
        data = yt.get_playlist(playlist_id, limit=_MAX_TRACKS + 1)
        if not isinstance(data, dict):
            raise PlaylistProviderError("youtube playlist response was not an object")
        raw_tracks = data.get("tracks")
        if not isinstance(raw_tracks, list):
            raise PlaylistProviderError("youtube playlist response had no track list")
        tracks = []
        for t in raw_tracks:
            if not isinstance(t, dict):
                raise PlaylistProviderError("youtube playlist track was not an object")
            title = t.get("title", "")
            if not isinstance(title, str):
                raise PlaylistProviderError("youtube playlist track title was not text")
            if not title.strip():
                continue
            artists = t.get("artists", [])
            if not isinstance(artists, list):
                raise PlaylistProviderError("youtube playlist artists were not a list")
            artist = "Unknown"
            if artists:
                if not isinstance(artists[0], dict):
                    raise PlaylistProviderError("youtube playlist artist was not an object")
                artist_value = artists[0].get("name")
                if not isinstance(artist_value, str):
                    raise PlaylistProviderError("youtube playlist artist name was not text")
                artist = artist_value
            album_info = t.get("album")
            if album_info is not None and not isinstance(album_info, dict):
                raise PlaylistProviderError("youtube playlist album was not an object")
            album = album_info.get("name") if album_info else None
            if album is not None and not isinstance(album, str):
                raise PlaylistProviderError("youtube playlist album name was not text")
            tracks.append({"title": title, "artist": artist, "album": album})
        return tracks

    try:
        raw = await asyncio.to_thread(_fetch)
    except PlaylistProviderError:
        raise
    except httpx.HTTPError:
        raise
    except Exception as exc:
        raise PlaylistProviderError("youtube playlist request failed") from exc
    truncated = len(raw) > _MAX_TRACKS
    return raw[:_MAX_TRACKS], truncated


# --- YouTube title preprocessing ---

# Tags to strip from titles. Brackets cover ASCII, fullwidth and 【】 forms —
# a fullwidth 【MV】 prefix otherwise reaches the profile prompt as an artist.
_NOISE_TAGS = re.compile(
    r'\s*[\[\(（【]'
    r'(?:Official\s*(?:Video|Audio|Music\s*Video|MV|Lyric\s*Video)?'
    r'|Lyrics?|Lyric\s*Video'
    r'|M/?V|MV'
    r'|HD|HQ|4K'
    r'|Audio|Visualizer'
    r'|FREE\s*(?:DOWNLOAD|DL)'
    r'|NCS\s*Release|Monstercat(?:\s*Release)?'
    r'|Subbed|English\s*Sub(?:bed|s)?'
    r'|Karaoke[^)\]】）]*'
    r'|TV\s*Size'
    r'|Audio\s*Archives?'
    r'|DANCE\s*PERFORMANCE\s*VIDEO'
    r'|Copyright\s*Free(?:\s*Music)?'
    r')[\]\)）】]',
    re.IGNORECASE,
)

# Pipe suffixes like "| A COLORS SHOW", "| Genre | NCS..."
_PIPE_SUFFIX = re.compile(r'\s*\|.*$')

# CJK bracket patterns: tag】 and 「title」
_CJK_FULL_PATTERN = re.compile(r'^【[^】]*】\s*(.+?)「(.+?)」')
_CJK_BRACKET_ARTIST = re.compile(r'^【([^】]+)】\s*\d*\.?\s*(.+)')


def _clean_youtube_title(title: str) -> str:
    """Remove noise tags from YouTube title."""
    title = _NOISE_TAGS.sub('', title)
    title = _PIPE_SUFFIX.sub('', title)
    return title.strip()


def _extract_artist_from_title(title: str) -> tuple[str, str] | None:
    """(artist, song_title) from a YouTube video title, None if no match."""

    m = _CJK_FULL_PATTERN.match(title)
    if m:
        return m.group(1).strip(), m.group(2).strip()

    m = _CJK_BRACKET_ARTIST.match(title)
    if m:
        return m.group(1).strip(), m.group(2).strip()

    # "Artist - Title", only when the left side is Latin: a CJK left side is
    # more likely the song title than the artist.
    for sep in (' - ', ' – ', ' — '):
        if sep in title:
            parts = title.split(sep, 1)
            artist = parts[0].strip()
            song = parts[1].strip()
            if artist and len(artist) <= 60 and not _is_primarily_cjk(artist):
                return artist, song

    return None


def _is_primarily_cjk(text: str) -> bool:
    """True when over half the letters are CJK."""
    if not text:
        return False
    cjk_count = 0
    latin_count = 0
    for ch in text:
        cp = ord(ch)
        # CJK Unified, Hiragana, Katakana, Hangul, fullwidth
        if (0x4E00 <= cp <= 0x9FFF or 0x3040 <= cp <= 0x309F
                or 0x30A0 <= cp <= 0x30FF or 0xAC00 <= cp <= 0xD7AF
                or 0xFF00 <= cp <= 0xFFEF):
            cjk_count += 1
        elif ch.isalpha():
            latin_count += 1
    total = cjk_count + latin_count
    return total > 0 and cjk_count / total > 0.5


def _normalize_artist_name(name: str) -> str:
    """Normalize an artist name for comparison."""
    return name.lower().strip()


def _preprocess_youtube_tracks(tracks: list[dict]) -> list[dict]:
    """Clean YouTube playlist tracks: fix artist names from titles, remove noise."""
    # Artist frequency cross-validates the API artist against title parsing.
    api_artist_counts = Counter(
        t.get("artist", "")
        for t in tracks
        if _clean_youtube_title(t.get("title", "")).strip()
    )

    processed = []
    for t in tracks:
        title = t.get("title", "")
        api_artist = t.get("artist", "Unknown")
        album = t.get("album")

        # A " - Topic" channel is the artist's auto-generated one.
        if api_artist.endswith(" - Topic"):
            real_artist = api_artist.removesuffix(" - Topic").strip()
            processed.append({"title": title, "artist": real_artist, "album": album})
            continue

        cleaned_title = _clean_youtube_title(title)
        extracted = _extract_artist_from_title(cleaned_title)

        if extracted:
            extracted_artist, extracted_song = extracted

            api_norm = _normalize_artist_name(api_artist)
            api_in_title = api_norm in _normalize_artist_name(cleaned_title)

            # An artist recurring across the playlist is real, not a channel.
            api_is_frequent = api_artist_counts.get(api_artist, 0) >= 3

            if api_in_title or api_is_frequent:
                processed.append({"title": cleaned_title, "artist": api_artist, "album": album})
            else:
                # Absent from the title and infrequent — probably a channel.
                processed.append({"title": extracted_song, "artist": extracted_artist, "album": album})
        else:
            processed.append({"title": cleaned_title, "artist": api_artist, "album": album})

    return [track for track in processed if track["title"].strip()]


async def _enrich_tracks(
    tracks: list[dict], progress: Progress | None = None
) -> list[dict]:
    """Best-effort enrichment; unmatched tracks pass through unchanged. `progress`
    is told each completion, since the gather reports nothing until all are done."""
    sem = asyncio.Semaphore(_PLAYLIST_ENRICH_CONCURRENCY)
    completed = 0

    async def _bounded(t: dict) -> tuple[dict, dict[str, str]]:
        nonlocal completed
        async with sem:
            if not t.get("title") or not t.get("artist"):
                logger.debug("malformed playlist item missing title or artist: %r", t)
            enriched = await enrichment_cascade.enrich_track(t)
        completed += 1
        if progress is not None:
            await progress(completed, len(tracks))
        return enriched

    results = await asyncio.gather(*[_bounded(t) for t in tracks])
    enriched_tracks = [track for track, _ in results]
    stats = [track_stats for _, track_stats in results]

    logger.info(
        "playlist/profile enrichment finished: total=%d musicbrainz_applied=%d musicbrainz_hit=%d "
        "deezer_hit=%d deezer_miss=%d deezer_error=%d lastfm_hit=%d lastfm_miss=%d lastfm_error=%d "
        "discogs_hit=%d discogs_miss=%d discogs_error=%d discogs_skipped=%d discogs_disabled=%d "
        "unresolved_no_genre_signal=%d",
        len(enriched_tracks),
        _count_status(stats, "musicbrainz", "hit"),
        _count_status(stats, "musicbrainz", "hit"),
        _count_status(stats, "deezer", "hit"),
        _count_status(stats, "deezer", "miss"),
        _count_status(stats, "deezer", "error"),
        _count_status(stats, "lastfm", "hit"),
        _count_status(stats, "lastfm", "miss"),
        _count_status(stats, "lastfm", "error"),
        _count_status(stats, "discogs", "hit"),
        _count_status(stats, "discogs", "miss"),
        _count_status(stats, "discogs", "error"),
        _count_status(stats, "discogs", "skipped"),
        _count_status(stats, "discogs", "disabled"),
        sum(1 for track in enriched_tracks if not has_enough_genre_signal(track)),
    )
    return enriched_tracks


def _count_status(stats: list[dict[str, str]], source: str, status: str) -> int:
    return sum(1 for track_stats in stats if track_stats.get(source) == status)


def deduplicate_tracks(tracks: list[dict]) -> list[dict]:
    """Keep the first track for each normalized artist/title pair."""
    deduplicated: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for track in tracks:
        key = track_key(track["artist"], track["title"])
        if key not in seen:
            seen.add(key)
            deduplicated.append(track)
    return deduplicated


async def extract_tracks_from_playlist(
    url: str, progress: Progress | None = None
) -> tuple[list[dict], bool, str]:
    """Extract and enrich tracks from a playlist URL, returning the track dicts,
    whether the cap cut the playlist short, and the detected source."""
    source = _detect_source(url)
    if source == "spotify":
        tracks, truncated = await _fetch_spotify_tracks(url)
    elif source == "youtube":
        raw, truncated = await _fetch_youtube_tracks(url)
        tracks = _preprocess_youtube_tracks(raw)
    elif source == "deezer":
        tracks, truncated = await _fetch_deezer_tracks(url)
    else:
        raise UnsupportedPlaylistUrl()
    logger.info("playlist/profile enrichment started: source=%s track_count=%d", source, len(tracks))
    return await _enrich_tracks(tracks, progress), truncated, source


def _prompt_safe(text: str) -> str:
    """Strip angle brackets from prompt-bound strings so a title carrying
    `</playlist_content>` cannot close the block and speak as the system."""
    return text.replace("<", "").replace(">", "")


def _format_enrichment(t: dict) -> str:
    """Render the optional enrichment sections appended to a track line."""
    parts: list[str] = []
    genres = t.get("genres") or []
    if genres:
        parts.append(f"[genres: {_prompt_safe(', '.join(genres[:4]))}]")
    tags = t.get("tags") or []
    if tags:
        parts.append(f"[tags: {_prompt_safe(', '.join(tags[:3]))}]")
    country = t.get("country")
    if country:
        parts.append(f"[country: {_prompt_safe(country)}]")
    instruments = t.get("instruments") or []
    if instruments:
        parts.append(f"[instruments: {_prompt_safe(', '.join(instruments[:3]))}]")
    return (" " + " ".join(parts)) if parts else ""


def format_tracks_for_prompt(tracks: list[dict]) -> str:
    """Format track list with artist frequency analysis."""
    deduped = deduplicate_tracks(tracks)
    artist_counts = Counter(t["artist"] for t in deduped if t["artist"] != "Unknown")

    lines = []
    for t in deduped:
        line = f'- "{_prompt_safe(t["title"])}" — {_prompt_safe(t["artist"])}'
        if t.get("album"):
            line += f" [{_prompt_safe(t['album'])}]"
        line += _format_enrichment(t)
        lines.append(line)

    top_artists = artist_counts.most_common(15)
    freq_lines = [f"{_prompt_safe(artist)} ({count}x)" for artist, count in top_artists if count > 1]

    result = f"Total: {len(lines)} songs\n\n"
    if freq_lines:
        result += f"Top frequent artists: {', '.join(freq_lines)}\n\n"
    result += "Tracks:\n" + "\n".join(lines)

    total = len(deduped)
    logger.info(
        "playlist/profile prompt built: deduped=%d raw=%d chars=%d",
        total,
        len(tracks),
        len(result),
    )
    # Per-track enrichment detail is debug-only: an import is up to 100 lines.
    if logger.isEnabledFor(logging.DEBUG):
        for idx, t in enumerate(deduped, start=1):
            logger.debug(
                "playlist/profile track %d/%d: %s — %s | genres=%s | tags=%s | country=%s | instruments=%s",
                idx,
                total,
                t.get("artist", "-"),
                t.get("title", "-"),
                ",".join(t.get("genres") or []) or "-",
                ",".join(t.get("tags") or []) or "-",
                t.get("country") or "-",
                ",".join(t.get("instruments") or []) or "-",
            )

    return result
