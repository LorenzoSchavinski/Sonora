"""Cross-script identity for keys that stay exact on disk.

MusicBrainz canonicalizes an artist to their native script ("ヨルシカ") while
the catalog providers, the planner's own strings and half the persisted rows
carry the romanized form ("Yorushika"). The §0 dedup keys are deliberately
script-preserving — `normalize_dedup_key` never romanizes, so unrelated CJK
titles whose transliterations happen to collide do not merge — which means the
same artist can hold two different keys depending on who spelled it.

Rather than romanize what we persist (permanent collision risk, and it would
invalidate every stored key), identity is widened at COMPARISON time: an index
keeps the exact keys it was given plus one romanized alias per key, and reaches
for the alias only when the exact lookup misses AND the two keys are OPPOSITE
script representations — a native-script key may alias-match a Latin one and
vice versa, never native-to-native. Romanization is evidence of identity only
across that boundary: 时 and 十 both romanize to "shi" without being the same
word, so allowing native-to-native would merge unrelated artists and tracks.
A Latin-only pool therefore behaves exactly as it did before and never pays for
the romanization pass — the alias table is not even built until a non-Latin
string is in play.

The gate is applied per key COMPONENT, so a mixed key like ("ヨルシカ", "Say It
Ain't So") still folds onto ("Yorushika", "Say It Ain't So"): the artist halves
are opposite scripts, the title halves are simply equal.

That pairwise gate is not enough on its own, because "same identity" is not
transitive under it. If 时 and 十 are both in play and a Latin "Shi" meets them,
each pair is native-vs-Latin and each looks legitimate — so the Latin spelling
becomes a bridge and two unrelated words end up as one identity. The alias
table therefore holds the whole BUCKET of keys sharing a romanization, and
confers identity only when that bucket can name a single thing: at most two
distinct keys, and, when there are two, opposite-script ones. A key and its
other-script spelling is the entire population an alias is allowed to have.
Anything more (two natives, two Latins, or three keys) makes the alias inert —
those keys keep their exact identity, and exact matching is untouched; identity
simply stops widening where the romanization stopped naming one thing.

A bucket is only as honest as the population it was built from, which is why
the batch being compared has to be in it. A pool of authoritative keys alone —
a blocklist, the profile's core artists, the exposure counters — holds one key
per alias no matter how many candidates are about to be tested against it, so
two native candidates sharing one Latin key's romanization would each meet a
one-member bucket, each look like the single legitimate pair, and each fold
onto it: one blocked artist, two artists blocked. Those candidates are
therefore registered as `probes` — keys that join the buckets without joining
the pool. `canonical` still answers only with pool keys, and no key the index
was never shown is widened at all: an unseen key hides both itself and the twin
that would have made its romanization ambiguous.

Ambiguity consequently fails OPEN, in both directions this is used, and that is
a deliberate trade rather than an oversight. A blocklist declines to block, so
a genuinely blocked track can slip through under a contested romanization — the
exact key still catches the spelling that was actually stored, and losing two
valid tracks to one block is the worse failure. A profile pool declines to
credit, so a contested candidate takes neither the core bonus, the exposure
penalty nor the novelty drop: it is scored as the unidentified artist it is.

Two lookups sit on that table. `canonical` answers "which pool key is this",
exact match first, and is what blocklist- and profile-style pools want. `peer`
answers "which OTHER registered key is this one's other-script spelling",
ignoring the probe's own pool membership — what an in-batch grouping pass needs
once it has registered every key up front (see app/services/dedup.py).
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
    """Exact-first, alias-fallback lookup over a fixed set of dedup keys.

    Subclasses supply the four key-shape hooks below. `keys` — the pool the
    index is ABOUT, and the only thing `canonical` will answer with — is taken
    ALREADY in dedup form (what every collection in this codebase persists and
    passes around). `probes` — the batch that will be asked about, present so
    the buckets can see the crowd — is normalized on the way in, like
    `canonical`'s argument, because it arrives as live provider credits
    rather than as stored keys.
    """

    def __init__(self, keys: Iterable[K] = (), *, probes: Iterable[K] = ()) -> None:
        self._keys: set[K] = set(keys)
        self._probes: set[K] = {self._normalize(probe) for probe in probes}
        # alias -> the distinct keys that romanize to it, or None once the
        # bucket outgrew what one identity can be (see module docstring).
        # Built on first use: romanizing a large blocklist costs real time, and
        # a request with no non-Latin text anywhere never consults it.
        self._by_alias: dict[K, tuple[K, ...] | None] | None = None
        self._has_non_latin = any(
            self._is_non_latin(key) for key in (*self._keys, *self._probes)
        )

    def canonical(self, value: K) -> K:
        """The pool key `value` identifies, or its own key when unknown.

        A probe is never an answer: probes are registered to make the buckets
        honest, not to be identified with.
        """
        key = self._normalize(value)
        if key in self._keys:
            return key
        peer = self._peer(key)
        return peer if peer is not None and peer in self._keys else key

    def peer(self, value: K) -> K | None:
        """The registered key that is `value` spelled in the other script.

        None when there is no such key, or when the romanization is shared by
        too many keys to name one identity. Unlike `canonical` this ignores
        whether `value` is itself a POOL key, so it stays meaningful for a
        batch that registered everything up front — but `value` must be part of
        that registered population either way.
        """
        return self._peer(self._normalize(value))

    def __contains__(self, value: K) -> bool:
        return self.canonical(value) in self._keys

    def _peer(self, key: K) -> K | None:
        """`peer` over an already-normalized key."""
        # A key the index never saw cannot be judged: its bucket is missing at
        # least itself, and possibly the twin that would make its romanization
        # ambiguous. Widening is a statement about the population, so it is
        # refused for anything outside it.
        if key not in self._keys and key not in self._probes:
            return None
        # Necessary condition for any alias hit: opposite scripts need a
        # non-Latin side somewhere. Checking it before the table keeps a
        # Latin-only population from ever building one.
        if not self._has_non_latin:
            return None
        members = self._aliases().get(self._alias(key))
        if members is None:
            return None
        # Whatever else shares the romanization has to be exactly one key, and
        # it has to be the other script's spelling. Two candidates mean the
        # alias names neither of them in particular.
        others = [member for member in members if member != key]
        if len(others) != 1 or not self._opposite_scripts(key, others[0]):
            return None
        return others[0]

    def _aliases(self) -> dict[K, tuple[K, ...] | None]:
        if self._by_alias is None:
            # Order-independent by construction: a bucket is kept whole and
            # judged as a whole, never awarded to whichever key came first
            # (§11 orders on these keys and must not drift across processes).
            # Pool and probes share the buckets — being contested is a property
            # of the romanization, not of which side of the comparison a key
            # sits on.
            self._by_alias = {}
            for key in self._keys | self._probes:
                self._record(self._by_alias, self._alias(key), key)
        return self._by_alias

    @staticmethod
    def _record(
        table: dict[K, tuple[K, ...] | None], alias: K, key: K
    ) -> None:
        """File a distinct key under its alias, collapsing an oversized bucket.

        Two members is the most an alias can carry and still mean something (a
        key and its other-script spelling); past that it means nothing, and
        None records that dead state instead of a growing list nobody reads.
        Each key is filed once: the population is fixed at construction and is
        walked as a set.
        """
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
        """Whether two alias-equal keys are proven opposite-script spellings of
        one identity, rather than two natives that merely romanize alike."""
        raise NotImplementedError


class ArtistAliasIndex(_AliasIndex[str]):
    """Artist keys: exclusion/seed blocks, profile core artists, exposure
    counts, hint dedup, the ranker's diversity counter."""

    _normalize = staticmethod(normalize_dedup_key)
    _alias = staticmethod(loose_key)
    _is_non_latin = staticmethod(contains_non_latin_letter)
    _opposite_scripts = staticmethod(opposite_scripts)


class TrackAliasIndex(_AliasIndex[tuple[str, str]]):
    """(artist, title) keys: seed-song blocks, the active blocklist, batch
    identity in catalog verification and enrichment.

    Buckets are keyed by the COMPOSITE alias, not by either half: what a lookup
    rides on is the pair, so two tracks only crowd each other out when both
    halves romanize alike. An artist whose romanization is shared across the
    index keeps the fallback for every title that is uncontested under it —
    ("夏目", "时") and ("夏目", "十") fill only the ("natsume", "shi") bucket,
    while ("夏目", "Misery") still folds onto ("Natsume", "Misery").
    """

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
        # Per component: a half is either literally the same key or the other
        # script's spelling of it. Both halves being equal is unreachable —
        # that is the exact hit, handled before the alias pass.
        return all(
            a == b or opposite_scripts(a, b) for a, b in zip(probe, indexed)
        )
