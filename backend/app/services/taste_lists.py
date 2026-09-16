"""User-typed taste lists: the normalization and vocabulary check the edit route
and an edited accept share before a list reaches the profile."""
from collections.abc import Iterable

from app.llm.prompts.taste_vocab import ALL_GENRES, ALL_INSTRUMENTS, canonical_taste_term

_VOCABS = {"genres": frozenset(ALL_GENRES), "instruments": frozenset(ALL_INSTRUMENTS)}


class UnknownTermsError(ValueError):
    """Genres or instruments the controlled vocabulary does not hold."""

    def __init__(self, terms: list[str]):
        super().__init__(f"unknown taste terms: {terms}")
        self.terms = terms


def normalize_list(values: Iterable[str]) -> list[str]:
    """Trimmed, blank-free, deduplicated case-insensitively on the first spelling."""
    kept: dict[str, str] = {}
    for value in values:
        term = value.strip()
        if term and term.casefold() not in kept:
            kept[term.casefold()] = term
    return list(kept.values())


def unknown_terms(genres: Iterable[str] = (), instruments: Iterable[str] = ()) -> list[str]:
    """The typed genres and instruments whose canonical spelling is off-vocabulary."""
    return [
        term
        for name, terms in (("genres", genres), ("instruments", instruments))
        for term in terms
        if canonical_taste_term(term) not in _VOCABS[name]
    ]
