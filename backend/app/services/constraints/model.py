"""Constraint-builder output contracts.

ConstraintSet feeds the proposer and ranker; ConflictOverride forces ask_followup.
"""
from collections.abc import Iterable, Sequence
from copy import copy
from dataclasses import dataclass, field

from app.catalog.alias_index import ArtistAliasIndex, TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key

# One tag for every builder fan-out phase (resolution, hints, gap-fill), appended
# once per stalled phase and never deduped, so its count is how many stalled.
BUILDER_TIMEOUT = "builder_timeout"


def avoid_artist_index(avoid: Iterable[str], probes: Iterable[str]) -> ArtistAliasIndex:
    """Which artist each avoid term names: the avoid gate and the builder's
    conflict question must agree on it, cross-script spellings included."""
    return ArtistAliasIndex(
        {key for term in avoid if (key := normalize_dedup_key(term))}, probes=probes
    )


@dataclass
class ResolvedArtist:
    """A planner artist reference after MB canonicalization."""
    query: str                          # planner's string
    resolved: bool
    artist_id: int | None = None        # MB row id — needed by the hint primitives
    mbid: str | None = None
    canonical_name: str | None = None
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    country: str | None = None          # ISO alpha-2 or None
    bio: str | None = None              # Discogs profile, Last.fm fallback — unverified
    members: list[str] = field(default_factory=list)  # Discogs group lineup, unverified
    # No answer was ever obtained. Without it an MB outage reaches the listener
    # as "that artist does not exist".
    lookup_failed: bool = False
    # MB answered and holds no such artist — the opposite of `lookup_failed`, and
    # independent of `resolved`: the Last.fm tag rescue may still ground it.
    mb_absent: bool = False

    @property
    def name(self) -> str:
        """Canonical name, falling back to the query when unresolved."""
        return self.canonical_name or self.query


@dataclass
class ResolvedSong:
    """A planner song reference after MB recording resolution."""
    query_artist: str | None
    query_title: str
    resolved: bool
    mbid: str | None = None
    canonical_title: str | None = None
    artist_name: str | None = None
    tag_vector: list[str] = field(default_factory=list)
    interpretation_note: str | None = None  # title-only ambiguity disclosure
    # Neither the MB recording query nor the Last.fm rescue answered. A song has
    # no discography fallback, so absence cannot be claimed.
    lookup_failed: bool = False
    # Grounded from Last.fm track tags after MB reported no such recording: the
    # names are then the planner's own strings and the tag vector Last.fm's alone.
    lastfm_grounded: bool = False


@dataclass
class HintList:
    """One source's related-artist hints; the trust label reaches the prompt."""
    source: str    # "mb_tag_neighbors" | "mb_relationships" | "lastfm_similar" | "deezer_related"
    names: list[str]  # shuffled, seeded PRNG
    trust: str = "low"


@dataclass
class GroundingContext:
    seed_artists: list[ResolvedArtist]
    seed_songs: list[ResolvedSong]
    hints: list[HintList]


@dataclass
class Gates:
    artist_blocks: set[str]        # normalize_dedup_key'd: exclude_artists ∪ seed artists
    track_blocks: set[tuple[str, str]]  # track_key'd seed songs
    focus_artist: ResolvedArtist | None  # more_by_artist branch
    exclude_genres: list[str]      # raw names; matching via stem_jaccard downstream
    genre_gate: list[str] | None   # genres_wanted.values iff exclusive, else None
    country_gate: list[str] | None  # ISO codes iff exclusive, else None
    # Durable rejections: genres or artists.
    avoid: list[str] = field(default_factory=list)
    # Cross-script companions to the block sets, since MB canonicalizes to native
    # script while the catalog credits the romanization. Bind with `for_batch`.
    _artist_aliases: ArtistAliasIndex = field(init=False, repr=False, compare=False)
    _track_aliases: TrackAliasIndex = field(init=False, repr=False, compare=False)
    _avoid_aliases: ArtistAliasIndex = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._bind(())

    def for_batch(self, candidates: Sequence[CandidateTrack]) -> "Gates":
        """These gates with their membership tests bound to one batch. A copy, not
        a rebind: one turn gates the enriched candidates, then the ranked pool."""
        bound = copy(self)
        bound._bind(candidates)
        return bound

    def _bind(self, candidates: Sequence[CandidateTrack]) -> None:
        artists = [candidate.artist for candidate in candidates]
        self._artist_aliases = ArtistAliasIndex(self.artist_blocks, probes=artists)
        self._track_aliases = TrackAliasIndex(
            self.track_blocks,
            probes=((candidate.artist, candidate.title) for candidate in candidates),
        )
        self._avoid_aliases = avoid_artist_index(self.avoid, probes=artists)

    def blocks_artist(self, artist: str) -> bool:
        """Membership test, cross-script tolerant within the bound batch. An alias
        blocks only when it names a single candidate."""
        return artist in self._artist_aliases

    def avoids_artist(self, artist: str) -> bool:
        return artist in self._avoid_aliases

    def blocks_track(self, artist: str, title: str) -> bool:
        """Seed-song membership test, same widening. Takes the raw credit: the
        index strips qualifiers itself."""
        return (artist, title) in self._track_aliases


@dataclass
class RankerDirectives:
    """What the request asks the ranker for."""
    target_genres: list[str]       # precedence already applied
    target_countries: list[str]    # ISO codes
    novelty: bool                  # already forced False on more_by_artist
    fresh: bool                    # exposure guard already applied
    exclusive_genres: bool
    exclusive_countries: bool
    exclude_genres_active: bool    # drives the −0.05 unknown-genre term


@dataclass
class RankerContext:
    """The profile and exposure snapshot the ranker scores against, read once per
    turn. RankerDirectives is the request; this is the user's history."""
    profile_genres: list[str] = field(default_factory=list)     # lowercased
    core_artist_keys: set[str] = field(default_factory=set)     # profile core, normalized
    artist_exposure: dict[str, int] = field(default_factory=dict)  # artist_key → count
    genre_exposure: dict[str, int] = field(default_factory=dict)   # lowercased genre → count
    artist_sentiments: dict[str, int] = field(default_factory=dict)  # artist_key → likes − dislikes
    # Drives the ranker's empty-vector rule: 0.5 neutral without genre intent,
    # 0.0 + unverified_genre with it.
    genres_wanted_active: bool = False
    # Cross-script companions, same contract as Gates'. An unattributable credit
    # gets no core bonus, no exposure penalty and no sentiment nudge.
    _core_aliases: ArtistAliasIndex = field(init=False, repr=False, compare=False)
    _exposure_aliases: ArtistAliasIndex = field(init=False, repr=False, compare=False)
    _sentiment_aliases: ArtistAliasIndex = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._bind(())

    def for_batch(self, candidates: Sequence[CandidateTrack]) -> "RankerContext":
        """This history with its artist lookups bound to one batch (see Gates)."""
        bound = copy(self)
        bound._bind(candidates)
        return bound

    def _bind(self, candidates: Sequence[CandidateTrack]) -> None:
        artists = [candidate.artist for candidate in candidates]
        self._core_aliases = ArtistAliasIndex(self.core_artist_keys, probes=artists)
        self._exposure_aliases = ArtistAliasIndex(self.artist_exposure, probes=artists)
        self._sentiment_aliases = ArtistAliasIndex(self.artist_sentiments, probes=artists)

    def is_core_artist(self, artist: str) -> bool:
        """Profile-core membership under any spelling the bound batch can
        attribute to one artist."""
        return artist in self._core_aliases

    def exposure_of(self, artist: str) -> int:
        """Recommendation count for `artist` under the spelling it was persisted
        as. A credit the batch cannot attribute counts as unexposed."""
        return self.artist_exposure.get(self._exposure_aliases.canonical(artist), 0)

    def sentiment_of(self, artist: str) -> int:
        """Net feedback for `artist` under the spelling it was persisted as. A
        credit the batch cannot attribute counts as unrated."""
        return self.artist_sentiments.get(self._sentiment_aliases.canonical(artist), 0)


@dataclass
class ProposerDirectives:
    """What the proposer prompt consumes."""
    active_blocklist: set[tuple[str, str]]  # track_key pairs from MemoryService
    profile_grounded_only: bool    # all seeds confirmed missing + no other retrieval flag
    fresh_instruction: bool        # instruction-only, without exposure history
    desired_count: int = 30        # [TUNE]
    # The departure reference under novelty — NOT taste_features["avoid"], which
    # lives in Gates.avoid.
    novelty_profile_genres: list[str] = field(default_factory=list)
    avoid_core_artists: list[str] = field(default_factory=list)
    # Background taste the proposal grounds in; empty under novelty, which routes
    # the profile through the departure lists above.
    profile_brief: str = ""
    profile_genres: list[str] = field(default_factory=list)
    profile_core_artists: list[str] = field(default_factory=list)  # display names, not ranker keys
    profile_instruments: list[str] = field(default_factory=list)
    # "+ / -" lines of chat proposals and hand edits accepted since the last
    # rewrite: confirmed taste newer than the profile, so they win on conflict.
    recent_changes: list[str] = field(default_factory=list)


@dataclass
class ResponderDirectives:
    """The listener's taste, so the reply writer justifies against this listener.
    Steers no retrieval, only phrasing, and is never evidence about a candidate."""
    profile_brief: str = ""
    profile_genres: list[str] = field(default_factory=list)
    profile_core_artists: list[str] = field(default_factory=list)
    profile_avoid: list[str] = field(default_factory=list)
    # The proposer's recent_changes, kept on novelty and focus turns too.
    recent_changes: list[str] = field(default_factory=list)


@dataclass
class MemorySnapshot:
    """Separate memory sources carried into delivery evidence. Neither decays, and
    rejected history stays distinct from merely seen."""
    persisted_seen_history: set[tuple[str, str]] = field(default_factory=set)
    rejected_history: set[tuple[str, str]] = field(default_factory=set)


@dataclass
class ConstraintSet:
    grounding: GroundingContext
    gates: Gates
    ranker: RankerDirectives
    ranker_context: RankerContext
    proposer: ProposerDirectives
    responder: ResponderDirectives = field(default_factory=ResponderDirectives)
    memory: MemorySnapshot = field(default_factory=MemorySnapshot)
    # The only novelty signal the responder may frame on: `ranker.novelty` is also
    # False on an empty profile, where the framing survives.
    novelty_framing: bool = False
    # Lookup-failure log ("mb_unavailable", "seed_unresolved:X", ...) — degrade
    # is visible, never silent.
    degraded: list[str] = field(default_factory=list)


@dataclass
class ConflictOverride:
    """Authoritative override — the route answers with the question."""
    followup_question: str         # fixed reply in the profile language naming the conflict
    reason: str                    # "artist_conflict" | "genre_conflict" | "avoid_conflict"
    avoid_terms: tuple[str, ...] = ()  # avoid_conflict only: the asked terms, in profile order
