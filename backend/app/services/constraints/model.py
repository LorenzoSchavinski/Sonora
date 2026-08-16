"""Constraint-builder output contracts (spec §6.2).

ConstraintSet is what the proposer/ranker sub-blocks consume; ConflictOverride
is the §6.1 authoritative action override back to ask_followup.
"""
from dataclasses import dataclass, field


@dataclass
class ResolvedArtist:
    """A planner artist reference after MB canonicalization (§5.1/§5.3)."""
    query: str                          # planner's string
    resolved: bool
    artist_id: int | None = None        # MB row id — needed by the hint primitives
    mbid: str | None = None
    canonical_name: str | None = None
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    country: str | None = None          # ISO alpha-2 or None
    bio: str | None = None              # Last.fm gap-fill, optional

    @property
    def name(self) -> str:
        """Canonical name, falling back to the query when unresolved — the
        §6.1 comparison and gate key always have a string to work with."""
        return self.canonical_name or self.query


@dataclass
class ResolvedSong:
    """A planner song reference after MB recording resolution (§5.2)."""
    query_artist: str | None
    query_title: str
    resolved: bool
    mbid: str | None = None
    canonical_title: str | None = None
    artist_name: str | None = None
    tag_vector: list[str] = field(default_factory=list)
    interpretation_note: str | None = None  # title-only ambiguity disclosure (§5.2)


@dataclass
class HintList:
    """One source's related-artist hints (§6.2: every list carries a trust
    label; the proposer prompt renders "hints, may be wrong")."""
    source: str    # "mb_tag_neighbors" | "mb_relationships" | "lastfm_similar" | "deezer_related"
    names: list[str]  # shuffled, seeded PRNG (§5.1)
    trust: str = "low"


@dataclass
class GroundingContext:
    seed_artists: list[ResolvedArtist]
    seed_songs: list[ResolvedSong]
    hints: list[HintList]


@dataclass
class Gates:
    artist_blocks: set[str]        # normalize_dedup_key'd: exclude_artists ∪ seed artists (§5.1)
    track_blocks: set[tuple[str, str]]  # track_key'd seed songs (§5.2)
    focus_artist: ResolvedArtist | None  # more_by_artist branch (§5.3)
    exclude_genres: list[str]      # raw names; matching via stem_jaccard downstream
    genre_gate: list[str] | None   # genres_wanted.values iff exclusive, else None
    country_gate: list[str] | None  # ISO codes iff exclusive, else None


@dataclass
class RankerDirectives:
    """What the request asks the §11 ranker for."""
    target_genres: list[str]       # §5.10 precedence already applied
    target_countries: list[str]    # ISO codes
    novelty: bool                  # already forced False on more_by_artist (§5.10)
    fresh: bool                    # §5.9 exposure guard already applied
    exclusive_genres: bool
    exclusive_countries: bool
    exclude_genres_active: bool    # drives the −0.05 unknown-genre term
    profile_neutral: bool          # empty profile → profile-dependent terms 0 (§5.10)


@dataclass
class RankerContext:
    """The profile and exposure snapshot §11 scores against, read once per turn.

    Kept apart from RankerDirectives: those are the request, this is the user's
    history. All-empty is the §5.10 profile-neutral state, which is why the
    defaults are the neutral context and not a placeholder.
    """
    profile_genres: list[str] = field(default_factory=list)     # lowercased
    core_artist_keys: set[str] = field(default_factory=set)     # normalize_dedup_key'd
    artist_exposure: dict[str, int] = field(default_factory=dict)  # artist_key → count
    genre_exposure: dict[str, int] = field(default_factory=dict)   # lowercased genre → count
    # Mirrors genres_wanted.values being non-empty: drives §11's empty-vector
    # rule (0.5 neutral without genre intent, 0.0 + unverified_genre with it).
    genres_wanted_active: bool = False


@dataclass
class ProposerDirectives:
    """§7 consumer."""
    active_blocklist: set[tuple[str, str]]  # track_key pairs from MemoryService
    profile_grounded_only: bool    # all seeds unresolved + no other retrieval flag (§5.1)
    novelty_instruction: bool
    fresh_instruction: bool        # §5.9: instruction-only without exposure history
    desired_count: int = 30        # [TUNE]
    avoid_profile_genres: list[str] = field(default_factory=list)
    avoid_core_artists: list[str] = field(default_factory=list)


@dataclass
class ConstraintSet:
    grounding: GroundingContext
    gates: Gates
    ranker: RankerDirectives
    ranker_context: RankerContext
    proposer: ProposerDirectives
    # Lookup-failure log ("mb_unavailable", "seed_unresolved:X",
    # "country_dropped:Y", ...) — degrade is visible, never silent (§6.2).
    degraded: list[str] = field(default_factory=list)


@dataclass
class ConflictOverride:
    """§6.1 authoritative override — the route answers with the question."""
    followup_question: str         # deterministic English template naming the conflict (OWNER-7)
    reason: str                    # "artist_conflict" | "genre_conflict"
