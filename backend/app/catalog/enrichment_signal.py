from __future__ import annotations


def has_enough_genre_signal(track: dict) -> bool:
    genres = set(track.get("genres") or [])
    tags = set(track.get("tags") or [])
    return bool(genres) or len(tags) >= 2
