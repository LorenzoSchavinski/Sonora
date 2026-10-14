"""Per-call and per playlist x arm numbers for the profile ablation report."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from statistics import mean, median

from app.catalog.text_normalize import normalize_dedup_key, normalize_loose

# artists_core is defined in the profile prompt as artists with 2+ tracks.
CORE_MIN_TRACKS = 2


def artist_keys(name: str) -> set[str]:
    """Dedup key plus romanized key, so a romanized answer still matches a kana/hangul credit."""
    return {normalize_dedup_key(name), normalize_loose(name)} - {""}


@dataclass(frozen=True)
class PlaylistFacts:
    artist_keys: frozenset[str]
    core_artists: tuple[str, ...]


def playlist_facts(tracks: list[dict]) -> PlaylistFacts:
    counts = Counter(normalize_dedup_key(track["artist"]) for track in tracks if track["artist"] != "Unknown")
    names = {normalize_dedup_key(track["artist"]): track["artist"] for track in tracks}
    return PlaylistFacts(
        artist_keys=frozenset(key for track in tracks for key in artist_keys(track["artist"])),
        core_artists=tuple(names[key] for key, count in counts.items() if count >= CORE_MIN_TRACKS),
    )


def terms(features: dict, field: str) -> list[str]:
    """A taste_features list as strings; model output is not trusted to keep the contract."""
    values = features.get(field)
    return [value for value in values if isinstance(value, str)] if isinstance(values, list) else []



def call_metrics(features: dict, facts: PlaylistFacts) -> dict:
    genres = terms(features, "genres")
    artists = terms(features, "artists_core")
    answered = {key for artist in artists for key in artist_keys(artist)}
    return {
        "genre_count": len(genres),
        "genres_empty": not genres,
        "instrument_count": len(terms(features, "instruments")),
        "artists_core_count": len(artists),
        "artists_not_in_playlist": sum(1 for artist in artists if not artist_keys(artist) & facts.artist_keys),
        "core_recall": (
            sum(1 for artist in facts.core_artists if artist_keys(artist) & answered) / len(facts.core_artists)
            if facts.core_artists
            else None
        ),
    }


def jaccard(a: set[str], b: set[str]) -> float:
    """Two empty answers agree fully."""
    return len(a & b) / len(a | b) if a | b else 1.0


def mean_pairwise_jaccard(sets: list[set[str]]) -> float | None:
    if len(sets) < 2:
        return None
    return round(mean(jaccard(a, b) for a, b in combinations(sets, 2)), 3)


def _median(values: list) -> float | None:
    present = [value for value in values if value is not None]
    return round(median(present), 3) if present else None


def cell_metrics(features_per_rep: list[dict], facts: PlaylistFacts) -> dict:
    """Medians over the reps that returned taste_features; consistency compares those reps."""
    calls = [call_metrics(features, facts) for features in features_per_rep]
    summary = {
        field: _median([call[field] for call in calls])
        for field in (
            "genre_count",
            "instrument_count",
            "artists_core_count",
            "artists_not_in_playlist",
            "core_recall",
        )
    }
    summary["empty_genre_rate"] = round(mean(call["genres_empty"] for call in calls), 3) if calls else None
    summary["genre_consistency"] = mean_pairwise_jaccard(
        [set(terms(features, "genres")) for features in features_per_rep]
    )
    summary["artists_core_consistency"] = mean_pairwise_jaccard(
        [{normalize_dedup_key(artist) for artist in terms(features, "artists_core")} for features in features_per_rep]
    )
    return summary
