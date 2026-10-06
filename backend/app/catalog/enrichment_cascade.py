from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from app.catalog import deezer_lookup, discogs_lookup, lastfm_lookup, mb_lookup
from app.catalog.enrichment_signal import has_enough_genre_signal

logger = logging.getLogger(__name__)

Lookup = Callable[[str, str], Awaitable[dict[str, Any] | None]]

_LIST_FIELDS = ("genres", "tags", "instruments")
_SCALAR_FIELDS = (
    "artist_country",
    "country",
    "bpm",
    "release_date",
    "preview_url",
)
_SOURCES: tuple[tuple[str, Lookup], ...] = (
    ("musicbrainz", mb_lookup.lookup_track),
    ("deezer", deezer_lookup.lookup_track),
    ("lastfm", lastfm_lookup.lookup_track),
    ("discogs", discogs_lookup.lookup_track),
)


async def enrich_track(track: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Return enriched track and per-source status for playlist import summaries."""
    enriched = dict(track)
    stats = {name: "skipped" for name, _ in _SOURCES}
    title = str(enriched.get("title") or "").strip()
    artist = str(enriched.get("artist") or "").strip()

    if not title or not artist:
        logger.debug("enrichment skipped: missing title or artist title=%r artist=%r", title, artist)
        return enriched, stats

    for source, lookup in _SOURCES:
        if source != "musicbrainz" and has_enough_genre_signal(enriched):
            logger.debug(
                "enrichment %s skipped for %r by %r: genre signal already present genres=%d tags=%d",
                source,
                title,
                artist,
                len(enriched.get("genres") or []),
                len(enriched.get("tags") or []),
            )
            continue

        if source == "discogs" and not discogs_lookup.is_enabled():
            stats[source] = "disabled"
            logger.debug("enrichment discogs disabled for %r by %r", title, artist)
            continue

        try:
            if source == "deezer":
                deezer_album_id = enriched.get("deezer_album_id")
                result = await lookup(title, artist, album_id=deezer_album_id)
            else:
                result = await lookup(title, artist)
        except Exception as exc:
            stats[source] = "error"
            logger.warning(
                "%s lookup failed for %r by %r: %s: %s",
                source, title, artist, type(exc).__name__, exc,
            )
            logger.debug(
                "enrichment %s error for %r by %r: genres=%d tags=%d",
                source,
                title,
                artist,
                len(enriched.get("genres") or []),
                len(enriched.get("tags") or []),
            )
            continue

        if not result:
            stats[source] = "miss"
            logger.debug(
                "enrichment %s miss for %r by %r: genres=%d tags=%d",
                source,
                title,
                artist,
                len(enriched.get("genres") or []),
                len(enriched.get("tags") or []),
            )
            continue

        stats[source] = "hit"
        extras = _merge_fields(enriched, result)
        logger.debug(
            "enrichment %s hit for %r by %r: genres=%d tags=%d extras=%s",
            source,
            title,
            artist,
            len(enriched.get("genres") or []),
            len(enriched.get("tags") or []),
            ",".join(extras) if extras else "none",
        )

    return enriched, stats


def _merge_fields(track: dict[str, Any], result: dict[str, Any]) -> list[str]:
    extras: list[str] = []
    for field in _LIST_FIELDS:
        values = list(result.get(field) or [])
        # A playlist profile reads taste, so MB's artist-level lists join the track's.
        if field in mb_lookup.ARTIST_LEVEL:
            values += result.get(mb_lookup.ARTIST_LEVEL[field]) or []
        if not values:
            continue
        if _extend_unique(track, field, values):
            extras.append(field)

    for field in _SCALAR_FIELDS:
        if track.get(field):
            continue
        value = result.get(field)
        if value:
            track[field] = value
            if field not in ("artist_country", "country"):
                extras.append(field)
    return extras


def _extend_unique(track: dict[str, Any], field: str, values: list[Any]) -> bool:
    current = list(track.get(field) or [])
    seen = {str(value).strip().lower() for value in current if str(value).strip()}
    changed = False
    for value in values:
        if not isinstance(value, str):
            continue
        clean_value = value.strip()
        key = clean_value.lower()
        if not clean_value or key in seen:
            continue
        current.append(clean_value)
        seen.add(key)
        changed = True
    if changed:
        track[field] = current
    return changed
