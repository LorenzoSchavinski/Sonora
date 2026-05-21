import re
from collections import OrderedDict

from app.catalog.search.candidate import CandidateTrack

_FALLBACK_PRIORITY = ("deezer", "itunes", "youtube", "spotify")
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_WS = re.compile(r"\s+")

_SCALAR_FIELDS = (
    "preview_url",
    "cover_url",
    "external_url",
    "duration_ms",
    "itunes_broad_genre",
    "spotify_track_id",
    "spotify_popularity",
    "youtube_video_id",
    "youtube_artist_id",
    "youtube_album_id",
    "deezer_track_id",
    "deezer_artist_id",
    "deezer_album_id",
    "release_date",
    "album",
)
_LIST_FIELDS = ("itunes_genres", "spotify_artist_ids")


def dedup_and_merge(
    candidates: list[CandidateTrack],
    preferred_catalog: str,
) -> list[CandidateTrack]:
    if not candidates:
        return []

    def _norm(text: str) -> str:
        cleaned = _PUNCT.sub(" ", (text or "").lower().strip())
        return _WS.sub(" ", cleaned).strip()

    groups: "OrderedDict[tuple[str, str], list[CandidateTrack]]" = OrderedDict()
    for cand in candidates:
        key = (_norm(cand.title), _norm(cand.artist))
        groups.setdefault(key, []).append(cand)

    merged: list[CandidateTrack] = []
    for group in groups.values():
        primary = _pick_primary(group, preferred_catalog)
        for dup in group:
            if dup is primary:
                continue
            _fill_from(primary, dup)
        primary.alt_sources = sorted({d.source for d in group if d is not primary})
        merged.append(primary)
    return merged


def _pick_primary(
    group: list[CandidateTrack],
    preferred_catalog: str,
) -> CandidateTrack:
    for cand in group:
        if cand.source == preferred_catalog:
            return cand
    for source in _FALLBACK_PRIORITY:
        for cand in group:
            if cand.source == source:
                return cand
    return group[0]


def _fill_from(primary: CandidateTrack, dup: CandidateTrack) -> None:
    for name in _SCALAR_FIELDS:
        if _is_empty(getattr(primary, name)):
            value = getattr(dup, name)
            if not _is_empty(value):
                setattr(primary, name, value)
    for name in _LIST_FIELDS:
        if not getattr(primary, name):
            value = getattr(dup, name)
            if value:
                setattr(primary, name, list(value))


def _is_empty(value: object) -> bool:
    return value is None or value == ""
