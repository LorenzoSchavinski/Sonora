import asyncio
import json
import logging
import re
from collections import Counter

from app.catalog import enrichment_cascade
from app.catalog.enrichment_signal import has_enough_genre_signal
from app.models.profile import RECENT_RECS_MAX

logger = logging.getLogger(__name__)

_PLAYLIST_ENRICH_CONCURRENCY = 8


def _detect_source(url: str) -> str | None:
    """Detect playlist source from URL."""
    if "spotify.com/playlist" in url:
        return "spotify"
    if "music.youtube.com" in url and "list=" in url:
        return "youtube"
    if "youtube.com/playlist" in url:
        return "youtube"
    if "deezer.com/playlist" in url or "link.deezer.com" in url:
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
    """Extract numeric playlist ID from a canonical Deezer URL.
    Short links (link.deezer.com/s/...) are resolved upstream via HTTP redirect
    before reaching here."""
    match = _DEEZER_CANONICAL_RE.match(url.strip())
    return match.group(1) if match else None


async def _fetch_spotify_tracks(url: str) -> list[dict]:
    """Fetch tracks from a public Spotify playlist via the embed page.
    Cap: 100 tracks (Spotify embed limit). 
    """
    import json
    import httpx

    playlist_id = _extract_spotify_playlist_id(url)
    if not playlist_id:
        return []

    embed_url = f"https://open.spotify.com/embed/playlist/{playlist_id}"
    async with httpx.AsyncClient(follow_redirects=True, timeout=15.0) as client:
        resp = await client.get(embed_url, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        html = resp.text

    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html,
        re.DOTALL,
    )
    if not match:
        return []

    data = json.loads(match.group(1))
    track_list = (
        data.get("props", {})
        .get("pageProps", {})
        .get("state", {})
        .get("data", {})
        .get("entity", {})
        .get("trackList", [])
    )

    tracks: list[dict] = []
    for t in track_list:
        title = (t.get("title") or "").strip()
        artists = t.get("artists") or []
        artist = "Unknown"
        if artists and isinstance(artists[0], dict):
            artist = (artists[0].get("name") or "Unknown").strip()
        elif t.get("subtitle"):
            artist = t["subtitle"].strip()
        if title:
            tracks.append({"title": title, "artist": artist})
    return tracks


async def _fetch_deezer_tracks(url: str) -> list[dict]:
    """Fetch tracks from a public Deezer playlist via the public API. Cap: 100 tracks."""
    from urllib.parse import parse_qs, unquote, urlparse

    import httpx

    async with httpx.AsyncClient(follow_redirects=True, timeout=15.0) as client:
        if "link.deezer.com" in url:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            url = str(resp.url)
            if "link.deezer.com" in url:
                dest = parse_qs(urlparse(url).query).get("dest")
                if dest:
                    url = unquote(dest[0])

        playlist_id = _extract_deezer_playlist_id(url)
        if not playlist_id:
            return []

        tracks: list[dict] = []
        api_url = f"https://api.deezer.com/playlist/{playlist_id}/tracks?index=0&limit=100"
        while api_url and len(tracks) < 100:
            resp = await client.get(api_url)
            resp.raise_for_status()
            data = resp.json()
            for t in data.get("data", []):
                title = (t.get("title") or "").strip()
                artist = ((t.get("artist") or {}).get("name") or "").strip()
                album_obj = t.get("album") or {}
                album = (album_obj.get("title") or "").strip() or None
                album_id = album_obj.get("id") if isinstance(album_obj, dict) else None
                if title and artist:
                    track_dict: dict = {"title": title, "artist": artist, "album": album}
                    if album_id is not None:
                        track_dict["deezer_album_id"] = str(album_id)
                    tracks.append(track_dict)
            api_url = data.get("next")
    return tracks[:100]


async def _fetch_youtube_tracks(url: str) -> list[dict]:
    """Fetch tracks from a public YouTube Music playlist."""
    from ytmusicapi import YTMusic

    playlist_id = _extract_youtube_playlist_id(url)
    if not playlist_id:
        return []

    def _fetch():
        yt = YTMusic()
        data = yt.get_playlist(playlist_id, limit=100)
        tracks = []
        for t in data.get("tracks", []):
            artists = t.get("artists", [])
            artist = artists[0]["name"] if artists else "Unknown"
            album_info = t.get("album")
            album = album_info["name"] if album_info and isinstance(album_info, dict) else None
            tracks.append({"title": t.get("title", ""), "artist": artist, "album": album})
        return tracks

    return await asyncio.to_thread(_fetch)


# --- YouTube title preprocessing ---

# Tags to strip from titles (case-insensitive regex)
_NOISE_TAGS = re.compile(
    r'\s*[\[\(]'
    r'(?:Official\s*(?:Video|Audio|Music\s*Video|MV|Lyric\s*Video)?'
    r'|Lyrics?|Lyric\s*Video'
    r'|M/?V|MV'
    r'|HD|HQ|4K'
    r'|Audio|Visualizer'
    r'|FREE\s*(?:DOWNLOAD|DL)'
    r'|NCS\s*Release|Monstercat(?:\s*Release)?'
    r'|Subbed|English\s*Sub(?:bed|s)?'
    r'|Karaoke[^)\]]*'
    r'|TV\s*Size'
    r'|Audio\s*Archives?'
    r'|DANCE\s*PERFORMANCE\s*VIDEO'
    r'|Copyright\s*Free(?:\s*Music)?'
    r')[\]\)]',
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
    """Try to extract (artist, song_title) from a YouTube video title.
    Returns None if no pattern matches."""

    m = _CJK_FULL_PATTERN.match(title)
    if m:
        return m.group(1).strip(), m.group(2).strip()

    m = _CJK_BRACKET_ARTIST.match(title)
    if m:
        return m.group(1).strip(), m.group(2).strip()

    # Pattern: Artist - Title (space-dash-space or en-dash or em-dash)
    # Only extract if text before dash is primarily Latin (not CJK song title)
    for sep in (' - ', ' – ', ' — '):
        if sep in title:
            parts = title.split(sep, 1)
            artist = parts[0].strip()
            song = parts[1].strip()
            if artist and len(artist) <= 60 and not _is_primarily_cjk(artist):
                return artist, song

    return None


def _is_primarily_cjk(text: str) -> bool:
    """Check if text is primarily CJK characters (Japanese/Chinese/Korean).
    Used to distinguish song titles in Japanese/Chinese/Korean from artist names in Latin."""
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
    """Normalize artist name for comparison (lowercase, strip accents-ish)."""
    return name.lower().strip()


def _preprocess_youtube_tracks(tracks: list[dict]) -> list[dict]:
    """Clean YouTube playlist tracks: fix artist names from titles, remove noise."""
    # First pass: count API artist frequency for cross-validation
    api_artist_counts = Counter(t.get("artist", "") for t in tracks)

    processed = []
    for t in tracks:
        title = t.get("title", "")
        api_artist = t.get("artist", "Unknown")
        album = t.get("album")

        # Topic channel detection (channel ends with " - Topic")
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

            # Cross-validation: if API artist appears in 3+ tracks, it's a real artist
            api_is_frequent = api_artist_counts.get(api_artist, 0) >= 3

            if api_in_title or api_is_frequent:
                # API artist confirmed (in title or frequent) — keep, just clean title
                processed.append({"title": cleaned_title, "artist": api_artist, "album": album})
            else:
                # API artist NOT in title AND infrequent — probably a channel
                processed.append({"title": extracted_song, "artist": extracted_artist, "album": album})
        else:
            # Fallback: no pattern found, keep API artist, clean title
            processed.append({"title": cleaned_title, "artist": api_artist, "album": album})

    return processed


async def _enrich_tracks(tracks: list[dict]) -> list[dict]:
    """Best-effort enrichment for each track. Tracks without a match pass
    through unchanged. Concurrency capped to stay under catalog providers."""
    sem = asyncio.Semaphore(_PLAYLIST_ENRICH_CONCURRENCY)

    async def _bounded(t: dict) -> tuple[dict, dict[str, str]]:
        async with sem:
            if not t.get("title") or not t.get("artist"):
                logger.debug("malformed playlist item missing title or artist: %r", t)
            return await enrichment_cascade.enrich_track(t)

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


async def extract_tracks_from_playlist(url: str) -> list[dict]:
    """Extract + enrich tracks from a playlist URL. Returns list of dicts with
    at least {title, artist}; enriched tracks may also carry genres / tags /
    country / instruments."""
    source = _detect_source(url)
    if source == "spotify":
        tracks = await _fetch_spotify_tracks(url)
    elif source == "youtube":
        raw = await _fetch_youtube_tracks(url)
        tracks = _preprocess_youtube_tracks(raw)
    elif source == "deezer":
        tracks = await _fetch_deezer_tracks(url)
    else:
        raise ValueError("Unrecognized URL. Use a public playlist link from Spotify, YouTube Music, or Deezer.")
    logger.info("playlist/profile enrichment started: source=%s track_count=%d", source, len(tracks))
    return await _enrich_tracks(tracks)


def _format_enrichment(t: dict) -> str:
    """Render the optional enrichment sections appended to a track line."""
    parts: list[str] = []
    genres = t.get("genres") or []
    if genres:
        parts.append(f"[genres: {', '.join(genres[:4])}]")
    tags = t.get("tags") or []
    if tags:
        parts.append(f"[tags: {', '.join(tags[:3])}]")
    country = t.get("country")
    if country:
        parts.append(f"[country: {country}]")
    instruments = t.get("instruments") or []
    if instruments:
        parts.append(f"[instruments: {', '.join(instruments[:3])}]")
    return (" " + " ".join(parts)) if parts else ""


def format_tracks_for_prompt(tracks: list[dict]) -> str:
    """Format track list with artist frequency analysis."""
    artist_counts = Counter(t["artist"] for t in tracks if t["artist"] != "Unknown")

    lines = []
    deduped: list[dict] = []
    seen = set()
    for t in tracks:
        key = f"{t['title']}|{t['artist']}"
        if key not in seen:
            seen.add(key)
            deduped.append(t)
            line = f'- "{t["title"]}" — {t["artist"]}'
            if t.get("album"):
                line += f" [{t['album']}]"
            line += _format_enrichment(t)
            lines.append(line)

    top_artists = artist_counts.most_common(15)
    freq_lines = [f"{artist} ({count}x)" for artist, count in top_artists if count > 1]

    result = f"Total: {len(lines)} songs\n\n"
    if freq_lines:
        result += f"Top frequent artists: {', '.join(freq_lines)}\n\n"
    result += "Tracks:\n" + "\n".join(lines)

    # Dev visibility: dump the exact deduped+enriched tracks about to be sent
    # to the profile LLM.
    total = len(deduped)
    print(f"[playlist-import] starting profile LLM with {total} deduped tracks (raw={len(tracks)})", flush=True)
    for idx, t in enumerate(deduped, start=1):
        genres = t.get("genres") or []
        tags = t.get("tags") or []
        instruments = t.get("instruments") or []
        country = t.get("country") or "-"
        genres_str = ",".join(genres) if genres else "-"
        tags_str = ",".join(tags) if tags else "-"
        instruments_str = ",".join(instruments) if instruments else "-"
        print(
            f"[playlist-import] {idx}/{total} | {t.get('artist', '-')} — {t.get('title', '-')} | "
            f"genres={genres_str} | tags={tags_str} | country={country} | instruments={instruments_str}",
            flush=True,
        )
    print(f"[playlist-import] sending to LLM (chars={len(result)})", flush=True)

    return result


def build_recent_recs_payload(tracks: list[dict]) -> str:
    """Render the imported playlist as a recent_recs JSON payload."""
    seen: set[str] = set()
    entries: list[str] = []
    for t in tracks:
        artist = (t.get("artist") or "").strip()
        title = (t.get("title") or "").strip()
        if not artist or not title:
            continue
        entry = f"{artist} — {title}"
        if entry in seen:
            continue
        seen.add(entry)
        entries.append(entry)
        if len(entries) >= RECENT_RECS_MAX:
            break
    return json.dumps(entries)
