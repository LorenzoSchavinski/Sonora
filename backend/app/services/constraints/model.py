"""Constraint-builder output contracts (spec §6.2).

ConstraintSet is what the proposer/ranker sub-blocks consume; ConflictOverride
is the §6.1 authoritative action override back to ask_followup.

Gates and RankerContext also carry the §0 key pools their consumers test
candidates against. Those tests are BATCH-BOUND — `for_batch` before the first
one — because cross-script identity is a judgement about the candidate
population and not about one candidate at a time (app/catalog/alias_index.py).
"""
from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass, field

from app.catalog.alias_index import ArtistAliasIndex, TrackAliasIndex
from app.catalog.search.candidate import CandidateTrack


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
    bio: str | None = None              # Discogs profile, Last.fm fallback — unverified (§5.1/§5.3)
    members: list[str] = field(default_factory=list)  # Discogs group lineup, unverified
    # No answer was ever obtained for this reference: an MB query errored, or
    # the builder's deadline cancelled it before it ran. Set alongside
    # resolved=False by the resolvers, and additionally by the more_by branch
    # when the artist canonicalized but its discography lookup then failed —
    # both mean the opposite of a miss: unknown reference vs. our lookup never
    # happening. Without it the responder tells the listener their artist does
    # not exist whenever MusicBrainz is unavailable or slow.
    lookup_failed: bool = False
    # MusicBrainz answered and holds no such artist — the exact opposite of
    # `lookup_failed`, and independent of `resolved`: the Last.fm tag rescue in
    # seed_resolution may still ground the reference, and either way the more_by
    # branch owes it the non-MB discography fallback, which is the only listing
    # such an artist can get (artist_discography). A confirmed absence is the
    # only thing that sets it; after an outage we know nothing either way.
    mb_absent: bool = False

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
    # The reference's resolution never completed: the MB recording query never
    # answered (see ResolvedArtist), or the §5.2 Last.fm rescue MB's miss hands
    # off to never answered. A song has no discography fallback to recover with,
    # so either half being unreachable leaves us unable to say the recording is
    # absent — and the listener must not be told that it is.
    lookup_failed: bool = False
    # Grounded from Last.fm track tags after MB answered with no such recording
    # (seed_resolution.resolve_one_song). The names are then the planner's own
    # strings rather than an MB canonicalization and the tag vector is Last.fm's
    # alone — the song mirror of resolve_one_artist's tag rescue, which is
    # likewise recognizable by its absent MB ids.
    lastfm_grounded: bool = False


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
    # Cross-script companions to the two block sets: MB canonicalizes to native
    # script while the catalog credits the romanized form (or the reverse), so
    # the exact keys above miss the same artist/track under a different
    # spelling. The sets stay the §0 exact keys — mutating them after
    # construction would leave these stale, so nothing does.
    #
    # They are bound to a candidate batch rather than derived from the request
    # alone: a romanization only names one artist if the batch holds one
    # candidate spelling it, so an index that has seen only the blocks would
    # fold two distinct natives onto one blocked Latin key and drop both. Each
    # evaluator calls `for_batch` before its first test. Unbound, the tests
    # answer on exact keys only — the conservative half of the same rule.
    _artist_aliases: ArtistAliasIndex = field(init=False, repr=False, compare=False)
    _track_aliases: TrackAliasIndex = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._bind(())

    def for_batch(self, candidates: Sequence[CandidateTrack]) -> "Gates":
        """These gates with their membership tests bound to one batch.

        A copy rather than a rebind in place: one turn gates two different
        populations (the enriched candidates, then the ranked pool), and each
        must be judged against its own. The block sets are shared, not copied.
        """
        bound = copy(self)
        bound._bind(candidates)
        return bound

    def _bind(self, candidates: Sequence[CandidateTrack]) -> None:
        self._artist_aliases = ArtistAliasIndex(
            self.artist_blocks, probes=(candidate.artist for candidate in candidates)
        )
        self._track_aliases = TrackAliasIndex(
            self.track_blocks,
            probes=((candidate.artist, candidate.title) for candidate in candidates),
        )

    def blocks_artist(self, artist: str) -> bool:
        """§5.4/§5.5 membership test, cross-script tolerant within the bound
        batch (see alias_index): an exact key always blocks, an alias blocks
        only when it names a single candidate. A romanization several
        candidates share blocks none of them — the block would be as likely to
        erase an unrelated artist as to catch the excluded one."""
        return artist in self._artist_aliases

    def blocks_track(self, artist: str, title: str) -> bool:
        """§5.2 seed-song membership test, same widening and same fail-open on
        a contested romanization. Takes the raw credit: the index applies §0's
        qualifier stripping itself."""
        return (artist, title) in self._track_aliases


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
    # Cross-script companions, same contract as Gates': the profile keys and
    # the persisted exposure keys stay exact, the lookups widen, and they widen
    # only within the batch `for_batch` bound them to. A romanization two
    # credits in that batch share names neither of them, so neither is credited
    # — no core bonus, no exposure penalty, no §5.8 novelty drop.
    _core_aliases: ArtistAliasIndex = field(init=False, repr=False, compare=False)
    _exposure_aliases: ArtistAliasIndex = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._bind(())

    def for_batch(self, candidates: Sequence[CandidateTrack]) -> "RankerContext":
        """This history with its artist lookups bound to one batch (see Gates:
        the gates and the ranker score different populations of one turn)."""
        bound = copy(self)
        bound._bind(candidates)
        return bound

    def _bind(self, candidates: Sequence[CandidateTrack]) -> None:
        artists = [candidate.artist for candidate in candidates]
        self._core_aliases = ArtistAliasIndex(self.core_artist_keys, probes=artists)
        self._exposure_aliases = ArtistAliasIndex(self.artist_exposure, probes=artists)

    def is_core_artist(self, artist: str) -> bool:
        """§5.8/§11 profile-core membership under any spelling of the name that
        the bound batch can attribute to one artist."""
        return artist in self._core_aliases

    def exposure_of(self, artist: str) -> int:
        """§11 recommendation count for `artist` under the spelling it was
        persisted as, which need not be the one the catalog just credited. A
        credit the batch cannot attribute counts as unexposed."""
        return self.artist_exposure.get(self._exposure_aliases.canonical(artist), 0)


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
    # §5.1/§11 background taste: what the proposal grounds in when the request
    # leaves room for taste. Empty under novelty, which sends the same profile
    # through the avoid_ lists above as a departure reference; an exclusive
    # gate keeps it (owner, 2026-08-19) and the prompt subordinates it to the
    # gate. Display names for the prompt; normalized keys stay in RankerContext.
    profile_genres: list[str] = field(default_factory=list)
    profile_core_artists: list[str] = field(default_factory=list)


@dataclass
class ResponderDirectives:
    """§13 consumer (OWNER-14): the listener's taste, so the reply writer can
    justify against this listener rather than against per-candidate metadata
    alone — a pool of identically tagged candidates otherwise yields five
    paraphrases of one sentence.

    Kept apart from the proposer's copy because the two answer different
    questions: that one is withheld whenever the request grounds itself
    elsewhere (a seed, a novelty departure), while this one is present whenever
    a profile is, since it steers no retrieval and only says who is being
    written for. Display names for the prompt; hard enforcement stays with
    RankerContext's normalized keys, and §13's never-claim-unverified rule is
    untouched — this is phrasing context, never evidence about a candidate.

    All-empty is the §5.10 profile-neutral state, hence the neutral defaults.
    """
    profile_genres: list[str] = field(default_factory=list)
    profile_core_artists: list[str] = field(default_factory=list)


@dataclass
class ConstraintSet:
    grounding: GroundingContext
    gates: Gates
    ranker: RankerDirectives
    ranker_context: RankerContext
    proposer: ProposerDirectives
    responder: ResponderDirectives = field(default_factory=ResponderDirectives)
    # §13's novelty decision, and the only one the responder may frame on:
    # `ranker.novelty` is not it, because that one is also False on an empty
    # profile, where §5.8 keeps the framing and drops only the mechanisms.
    # False while wants_novelty is set means the request was made and §5.10
    # disabled it (more_by_artist) — the responder acknowledges that.
    novelty_framing: bool = False
    # Lookup-failure log ("mb_unavailable", "seed_unresolved:X",
    # "country_dropped:Y", ...) — degrade is visible, never silent (§6.2).
    degraded: list[str] = field(default_factory=list)


@dataclass
class ConflictOverride:
    """§6.1 authoritative override — the route answers with the question."""
    followup_question: str         # deterministic English template naming the conflict (OWNER-7)
    reason: str                    # "artist_conflict" | "genre_conflict"
