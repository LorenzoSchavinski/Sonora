"""Free-form genre tags cleaned for prompts and seed targets: lowercased, deduped,
source order kept; only junk is dropped, never a tag outside the vocabulary."""
from __future__ import annotations

from collections.abc import Iterable

from app.llm.prompts.taste_vocab import canonical_taste_term


def clean_tags(values: Iterable[str], artist: str | None = None) -> list[str]:
    """Drops tags with no letter or digit and a self-tag naming `artist`, which
    would otherwise tag a band named like a genre into that genre."""
    own_name = canonical_taste_term(artist.strip()) if artist else None
    terms = (canonical_taste_term(value.strip()) for value in values)
    return list(dict.fromkeys(
        t for t in terms if t != own_name and any(c.isalnum() for c in t)
    ))
