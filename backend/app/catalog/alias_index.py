"""Cross-script identity for keys that stay exact on disk: MB spells an artist
natively where the providers carry the romanization, so rather than romanize what
we store, identity is widened at COMPARISON time by the index below.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Generic, TypeVar

from app.catalog.text_normalize import (
    contains_non_latin_letter,
    loose_key,
    normalize_dedup_key,
    opposite_scripts,
    track_key,
)

K = TypeVar("K")


class _AliasIndex(Generic[K]):
    """Exact-first, alias-fallback lookup over a fixed set of dedup keys: an alias
    confers identity only when the keys sharing it name one thing."""

    def __init__(self, keys: Iterable[K] = (), *, probes: Iterable[K] = ()) -> None:
        self._keys: set[K] = set(keys)
        self._probes: set[K] = {self._normalize(probe) for probe in probes}
        # alias -> the distinct keys that romanize to it, or None once the bucket
        # outgrew one identity. Built on first use: romanizing a pool costs time.
        self._by_alias: dict[K, tuple[K, ...] | None] | None = None
        self._has_non_latin = any(
            self._is_non_latin(key) for key in (*self._keys, *self._probes)
        )

    def canonical(self, value: K) -> K:
        """The pool key `value` identifies, or its own key when unknown. Probes are
        registered to make the buckets honest, never to be an answer."""
        key = self._normalize(value)
        if key in self._keys:
            return key
        peer = self._peer(key)
        return peer if peer is not None and peer in self._keys else key

    def peer(self, value: K) -> K | None:
        """The registered key that is `value` spelled in the other script, or None
        when there is none or the romanization is shared too widely."""
        return self._peer(self._normalize(value))

    def __contains__(self, value: K) -> bool:
        return self.canonical(value) in self._keys

    def _peer(self, key: K) -> K | None:
        """`peer` over an already-normalized key. Ambiguity fails open."""
        # A key the index never saw cannot be judged: its bucket is missing itself,
        # and possibly the twin that would make its romanization ambiguous.
        if key not in self._keys and key not in self._probes:
            return None
        # Opposite scripts need a non-Latin side somewhere, so checking here
        # keeps a Latin-only population from ever building the table.
        if not self._has_non_latin:
            return None
        members = self._aliases().get(self._alias(key))
        if members is None:
            return None
        # Two candidates mean the alias names neither of them in particular.
        others = [member for member in members if member != key]
        if len(others) != 1 or not self._opposite_scripts(key, others[0]):
            return None
        return others[0]

    def _aliases(self) -> dict[K, tuple[K, ...] | None]:
        if self._by_alias is None:
            # Order-independent by construction: a bucket is judged whole, never
            # awarded to whichever key came first. Pool and probes share buckets.
            self._by_alias = {}
            for key in self._keys | self._probes:
                self._record(self._by_alias, self._alias(key), key)
        return self._by_alias

    @staticmethod
    def _record(
        table: dict[K, tuple[K, ...] | None], alias: K, key: K
    ) -> None:
        """File a distinct key under its alias, collapsing an oversized bucket: two
        members is the most an alias can carry and still mean something."""
        members = table.get(alias, ())
        if members is None:
            return
        table[alias] = members + (key,) if len(members) < 2 else None

    @staticmethod
    def _normalize(value: K) -> K:
        """Raw text (or an already-normalized key) → the exact dedup key."""
        raise NotImplementedError

    @staticmethod
    def _alias(key: K) -> K:
        """The romanized alias of a dedup key."""
        raise NotImplementedError

    @staticmethod
    def _is_non_latin(key: K) -> bool:
        """Whether the key carries script the alias pass could rewrite."""
        raise NotImplementedError

    @staticmethod
    def _opposite_scripts(probe: K, indexed: K) -> bool:
        """Whether two alias-equal keys are opposite-script spellings of one
        identity, rather than two natives that merely romanize alike."""
        raise NotImplementedError


class ArtistAliasIndex(_AliasIndex[str]):
    """Artist keys: exclusion/seed blocks, profile core artists, exposure
    counts, hint dedup, the ranker's diversity counter."""

    _normalize = staticmethod(normalize_dedup_key)
    _alias = staticmethod(loose_key)
    _is_non_latin = staticmethod(contains_non_latin_letter)
    _opposite_scripts = staticmethod(opposite_scripts)


class TrackAliasIndex(_AliasIndex[tuple[str, str]]):
    """(artist, title) keys: seed-song blocks, the active blocklist, batch identity.
    Buckets key on the COMPOSITE alias, so crowding needs both halves to collide."""

    @staticmethod
    def _normalize(value: tuple[str, str]) -> tuple[str, str]:
        # track_key also strips version qualifiers, so callers may hand this
        # raw provider text; on an already-formed key it is a no-op.
        return track_key(*value)

    @staticmethod
    def _alias(key: tuple[str, str]) -> tuple[str, str]:
        return loose_key(key[0]), loose_key(key[1])

    @staticmethod
    def _is_non_latin(key: tuple[str, str]) -> bool:
        return any(contains_non_latin_letter(part) for part in key)

    @staticmethod
    def _opposite_scripts(
        probe: tuple[str, str], indexed: tuple[str, str]
    ) -> bool:
        # Per component: a half is either the same key or the other script's
        # spelling of it. Both halves equal is the exact hit, handled earlier.
        return all(
            a == b or opposite_scripts(a, b) for a, b in zip(probe, indexed)
        )
