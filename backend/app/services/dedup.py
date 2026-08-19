from collections import OrderedDict

from app.catalog.alias_index import TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import track_key

_FALLBACK_PRIORITY = ("deezer", "itunes", "youtube", "spotify")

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

    # One identity per track for the whole batch: two providers spelling the
    # same track in different scripts must merge into one row instead of being
    # selected and persisted twice.
    #
    # Every key is registered before any grouping decision, because the index
    # only widens identity when a romanization names exactly one other key —
    # it has to see the whole batch to know that. Registering as we grouped
    # would hide the crowd from it: a romanized spelling arriving first would
    # be the only key on file, and two native titles that merely read alike
    # would each fold onto it, one legitimate-looking pair at a time. The extra
    # pass is one normalization over a batch of tens of candidates.
    keys = [track_key(c.artist, c.title) for c in candidates]
    batch = TrackAliasIndex(keys)

    # In-batch only — the group is keyed by the exact key of the first spelling
    # seen, which is what callers persist. `canonical` would just hand back the
    # key itself now that every key is indexed, so grouping asks for the
    # other-script spelling directly and joins its group if it has one.
    groups: "OrderedDict[tuple[str, str], list[CandidateTrack]]" = OrderedDict()
    for candidate, key in zip(candidates, keys):
        peer = batch.peer(key)
        groups.setdefault(peer if peer in groups else key, []).append(candidate)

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
