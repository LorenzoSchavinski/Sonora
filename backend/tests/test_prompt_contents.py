"""Prompt-content contract (spec §3, §5.1-§5.10, §13): what each LLM prompt
must and must not contain for a given request shape.

The tables below transcribe §5.10's interaction table plus the §5.1-§5.9
per-flag sections as cases. Three meta-tests keep them exhaustive as the flag
surface grows: `test_every_flag_is_exercised_by_the_tables` reads the flag set
off PlanFlags itself, so a tenth flag is unexercised the moment it is declared;
`test_every_interaction_row_is_bound` fails for any §5.10 row that names
neither a covering case nor a reason it cannot reach that prompt; and
`test_the_interaction_table_matches_the_spec` reads §5.10 out of the spec so the
transcription cannot quietly fall behind it. A new flag or a new combination
lands as a failing row, never as silence.

Assertions are on presence of content — a genre string, an artist name, a
section heading, a role — never whole sentences: rewording a prompt must not
cost fifty tests. Inputs run through the real `build_constraints` over stubbed
lookups (no network), because the failure these cover is a directive the
builder fills and the prompt never renders.
"""
import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

import pytest

from app.catalog.search.candidate import CandidateTrack
from app.llm.prompts.planner_prompt import PLANNER_SYSTEM_PROMPT, build_planner_prompt
from app.llm.prompts.proposer_prompt import build_proposer_prompt
from app.llm.prompts.responder_prompt import ShortageFacts, build_responder_prompt
from app.models.profile import UserProfile
from app.services import planner
from app.services.candidate_roles import EXPLICIT_GENRE_MATCH
from app.services.constraints import ConstraintSet, build_constraints
from app.services.constraints import hints, seed_resolution
from app.services.memory_service import MemoryService
from app.services.planner import PlanDecision, PlanFlags, ScopedValues

SESSION = "prompt-content"
USER_MESSAGE = "me recomenda algo"
K_DELIVER = 5
PROFILE_FEATURES = (
    '{"genres": ["J-Rock", "Symphonic Metal"], "artists_core": ["Ave Mujica"]}'
)

# The MB index the tables resolve against. Anything absent from it answers
# "no such artist/recording", which is what the unresolved-reference rows use.
MB_ARTISTS = {
    "slowdive": {
        "artist_id": 1, "mbid": "mb-1", "name": "Slowdive",
        "genres": ["shoegaze"], "tags": ["dream pop"], "country_code": "GB",
    },
    "ride": {
        "artist_id": 2, "mbid": "mb-2", "name": "Ride",
        "genres": ["shoegaze"], "tags": ["britpop"], "country_code": "GB",
    },
    "tame impala": {
        "artist_id": 3, "mbid": "mb-3", "name": "Tame Impala",
        "genres": ["psychedelic rock"], "tags": [], "country_code": "AU",
    },
}
MB_RECORDINGS = {
    "karma police": {
        "mbid": "mb-rec-1", "title": "Karma Police", "artist_name": "Radiohead",
        "artist_id": 9, "genres": ["art rock"], "tags": [],
    },
}


@pytest.fixture
def catalog(monkeypatch) -> None:
    """MB/Last.fm/Discogs/Deezer stubbed at the constraints modules' import
    sites: only the MB tables above resolve, every other source answers empty.
    Keeps the tables offline and their grounding deterministic."""
    async def resolve_artist(name):
        return MB_ARTISTS.get(name.lower())

    async def resolve_recording(title, artist=None):
        return MB_RECORDINGS.get(title.lower())

    async def nothing(*args, **kwargs):
        return None

    async def empty(*args, **kwargs):
        return []

    monkeypatch.setattr(seed_resolution, "resolve_artist", resolve_artist)
    monkeypatch.setattr(seed_resolution, "resolve_recording", resolve_recording)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", empty)
    monkeypatch.setattr(seed_resolution, "track_top_tags", empty)
    monkeypatch.setattr(seed_resolution, "artist_bio", nothing)
    monkeypatch.setattr(seed_resolution, "artist_info", nothing)
    monkeypatch.setattr(seed_resolution, "lastfm_enabled", lambda: True)
    monkeypatch.setattr(hints, "artist_tag_neighbors", empty)
    monkeypatch.setattr(hints, "artist_relationships", empty)
    monkeypatch.setattr(hints, "similar_artists", empty)
    monkeypatch.setattr(hints, "related_artists", empty)


@pytest.fixture
def memory(db) -> MemoryService:
    return MemoryService(db)


@dataclass
class Case:
    """One row: a request shape and what the prompt owes it. `must_not` carries
    the same weight as `must` — a genre that leaks past an exclusive gate or a
    profile rendered as a target under novelty is the failure, not the absence
    of a line."""
    id: str
    spec: str                                    # the clause this row transcribes
    flags: dict = field(default_factory=dict)    # PlanFlags kwargs
    profile: bool = False                        # store PROFILE_FEATURES for the session
    history: tuple[tuple[str, str], ...] = ()    # (artist, title) already recommended
    shortage: ShortageFacts | None = None        # responder only (§12)
    naive_wording: bool = False                  # proposer only (§15 arm 2)
    must: tuple[str, ...] = ()
    must_not: tuple[str, ...] = ()
    xfail: str | None = None                     # known spec violation: reported, not fixed


# -- proposer (§5, §7) -------------------------------------------------------

# §7's always-on skeleton, including the blocklist section the spec makes
# unconditional. Asserted on every row rather than in a row of its own.
PROPOSER_INVARIANTS = (
    "OUTPUT CONTRACT",
    'one JSON object with a single key "tracks"',
    "EFFECTIVE INTENT",
    "GROUNDING CONTEXT",
    "HARD RESTRICTIONS",
    "ACTIVE BLOCKLIST",
    "artist_key | canonical_title_key",
)

PROPOSER_CASES = (
    Case(
        id="bare_request_rich_profile",
        spec="§5.10 empty-profile row inverted, §11: with no flag at all the "
             "profile is the only thing that can ground the proposal",
        profile=True,
        must=(
            "explicit intent and the listener profile below",
            "Listener profile",
            'genres they listen to: "j-rock", "symphonic metal"',
            'artists they already listen to: "Ave Mujica"',
            "a reference point, not a target",
        ),
        must_not=("use explicit intent only", "Novelty avoid_profile_genres"),
    ),
    Case(
        id="bare_request_empty_profile",
        spec="§5.10 empty profile + any flag: no section, and no dangling heading",
        must=(
            "Retrieval: no seed context is available",
            "use explicit intent only",
            "No resolved seed context is available",
        ),
        must_not=("Listener profile", "genres they listen to",
                  "artists they already listen to"),
    ),
    Case(
        id="resolved_seed_artist",
        spec="§5.1: the seed's genre/tag space grounds the proposal and the seed "
             "itself is prohibited",
        flags={"similar_to_artists": ["Slowdive"]},
        profile=True,
        must=(
            "Artist similarity",
            "Resolved artist seeds:",
            "[resolved]",
            'genres: "shoegaze"',
            'Effective genre space: "shoegaze", "dream pop".',
            'Seed artists are also prohibited as recommendations: "Slowdive"',
        ),
        must_not=("Listener profile", "j-rock", "[unresolved]"),
    ),
    Case(
        id="all_seeds_unresolved",
        spec="§5.1 last bullet: the seed stays as a bare marked name and the "
             "proposer proceeds profile-grounded",
        flags={"similar_to_artists": ["Obscure Band"]},
        profile=True,
        must=(
            "seed references were not resolved",
            '"Obscure Band" [unresolved]',
            'genres they listen to: "j-rock", "symphonic metal"',
        ),
        must_not=("[resolved]",),
    ),
    Case(
        id="genres_wanted_non_exclusive",
        spec="§5.6 non-exclusive: no gate, and §11 scores 0.7·target + 0.3·profile, "
             "so the proposer sees both — with no gate to subordinate the taste to",
        flags={"genres_wanted": ScopedValues(values=["jazz"])},
        profile=True,
        must=(
            'Genre direction: "jazz" (preferred).',
            'Effective genre space: "jazz".',
            'genres they listen to: "j-rock", "symphonic metal"',
            "Propose tracks that fit this taste",
        ),
        must_not=("Exclusive genre gate", "(exclusive)", "overrides this taste"),
    ),
    Case(
        id="genres_wanted_exclusive",
        spec="§5.6 exclusive (owner, 2026-08-19): 'the profile must not dilute the "
             "gate' is a RANKER rule — the proposer keeps the taste so it proposes "
             "THIS listener's jazz, and the prompt subordinates it to the gate",
        flags={"genres_wanted": ScopedValues(values=["jazz"], exclusive=True)},
        profile=True,
        must=(
            'Genre direction: "jazz" (exclusive).',
            'Exclusive genre gate: keep proposals within "jazz"',
            'genres they listen to: "j-rock", "symphonic metal"',
            'artists they already listen to: "Ave Mujica"',
            "The exclusive gate below overrides this taste",
            "Never leave the gate to stay closer to the taste.",
        ),
    ),
    Case(
        id="countries_non_exclusive",
        spec="§5.7 non-exclusive: a locale preference, no gate",
        flags={"countries": ScopedValues(values=["Japan"])},
        profile=True,
        must=(
            'Country direction: "Japan" (preferred).',
            'Effective country codes: "JP".',
            "Country preference:",
            'genres they listen to: "j-rock", "symphonic metal"',
        ),
        must_not=("Exclusive country gate",),
    ),
    Case(
        id="countries_exclusive",
        spec="§5.7 exclusive: a hard country gate. The profile still grounds the "
             "genre space — it is the other axis — and stays subordinate to the gate",
        flags={"countries": ScopedValues(values=["Japan"], exclusive=True)},
        profile=True,
        must=(
            'Country direction: "Japan" (exclusive).',
            'Exclusive country gate: keep proposals within these artist country codes: "JP"',
            'genres they listen to: "j-rock", "symphonic metal"',
            "The exclusive gate below overrides this taste",
        ),
        must_not=("Country preference:", "Country exclusions: none."),
    ),
    Case(
        id="wants_novelty",
        spec="§5.8: the profile reaches the proposer as a departure reference and "
             "never as taste to propose within",
        flags={"wants_novelty": True},
        profile=True,
        must=(
            "leave the listener profile",
            'Novelty avoid_profile_genres: "j-rock", "symphonic metal".',
            'Novelty avoid_core_artists: "Ave Mujica".',
        ),
        must_not=("Listener profile", "genres they listen to",
                  "Propose tracks that fit this taste"),
    ),
    Case(
        id="wants_novelty_empty_profile",
        spec="§5.8 empty profile: novelty is a no-op; §5.10 empty profile + any flag",
        flags={"wants_novelty": True},
        must=("use explicit intent only",),
        must_not=("Novelty avoid_profile_genres", "leave the listener profile",
                  "Listener profile"),
    ),
    Case(
        id="wants_novelty_with_genres_wanted",
        spec="§5.8/§5.10: novelty operates inside the gates — the genre direction "
             "stands and the profile is still inverted",
        flags={"genres_wanted": ScopedValues(values=["jazz"]), "wants_novelty": True},
        profile=True,
        must=(
            'Genre direction: "jazz" (preferred).',
            "leave the listener profile",
            'Novelty avoid_profile_genres: "j-rock", "symphonic metal".',
        ),
        must_not=("Listener profile", "genres they listen to"),
    ),
    Case(
        id="wants_fresh_without_exposure",
        spec="§5.9: with no exposure records fresh is proposer-instruction-only",
        flags={"wants_fresh": True},
        profile=True,
        must=("Freshness: vary the proposal within the listener profile.",),
        must_not=("recent exposure",),
    ),
    Case(
        id="wants_fresh_with_exposure",
        spec="§5.9 with exposure records; §7 the active blocklist keys are rendered",
        flags={"wants_fresh": True},
        profile=True,
        history=(("Seen Artist", "Seen Song"),),
        must=("recent exposure", '"seen artist" | "seen song"'),
    ),
    Case(
        id="exclude_artists_and_genres",
        spec="§5.4/§5.5 and §5.10 restriction flags vs anything: restated to the "
             "proposer and registered in the deterministic gate",
        flags={"exclude_artists": ["Coldplay"], "exclude_genres": ["rap"]},
        profile=True,
        must=(
            'Excluded artist names: "Coldplay".',
            'deterministic artist gate: "coldplay"',
            'Excluded genres: "rap".',
        ),
        must_not=("Exclusive genre gate",),
    ),
    Case(
        id="seed_also_excluded",
        spec="§5.10 seed also in exclude_artists: exclusion wins, the seed leaves "
             "the grounding entirely",
        flags={"similar_to_artists": ["Slowdive"], "exclude_artists": ["Slowdive"]},
        profile=True,
        must=('Excluded artist names: "Slowdive".',
              "No resolved seed context is available."),
        must_not=("Resolved artist seeds:", "shoegaze"),
    ),
    Case(
        id="two_seed_artists",
        spec="§5.10 multiple seeds in one flag: grounding and blocks are the union",
        flags={"similar_to_artists": ["Slowdive", "Ride"]},
        must=(
            '"Slowdive" [resolved]',
            '"Ride" [resolved]',
            'Effective genre space: "shoegaze", "dream pop", "britpop".',
            'deterministic artist gate: "ride", "slowdive"',
        ),
    ),
    Case(
        id="seed_artist_and_seed_song",
        spec="§5.10 similar_to_artists + similar_to_songs: grounding merges and "
             "song tags outrank artist genres as the target",
        flags={"similar_to_artists": ["Slowdive"],
               "similar_to_songs": [{"artist": "", "title": "Karma Police"}]},
        must=(
            "Resolved artist seeds:",
            "Resolved song seeds:",
            "Radiohead / Karma Police",
            "interpretation:",
            'Effective genre space: "art rock".',
            '"radiohead" | "karma police"',
        ),
        must_not=('Effective genre space: "shoegaze"',),
    ),
    Case(
        id="exclusive_genres_and_countries",
        spec="§5.10 exclusive genres + exclusive countries: both gates apply (AND), "
             "and the profile grounds the proposal inside their intersection",
        flags={"genres_wanted": ScopedValues(values=["jazz"], exclusive=True),
               "countries": ScopedValues(values=["Japan"], exclusive=True)},
        profile=True,
        must=(
            'Exclusive genre gate: keep proposals within "jazz"',
            'Exclusive country gate: keep proposals within these artist country codes: "JP"',
            'genres they listen to: "j-rock", "symphonic metal"',
            "The exclusive gate below overrides this taste",
        ),
        must_not=("Country preference:",),
    ),
    Case(
        id="wants_novelty_with_seed",
        spec="§5.10 novelty + seed flags: the seed grounds the proposal, the "
             "profile inversion still applies (seeds are not the profile)",
        flags={"similar_to_artists": ["Slowdive"], "wants_novelty": True},
        profile=True,
        must=(
            "Resolved artist seeds:",
            '"Slowdive" [resolved]',
            'Novelty avoid_profile_genres: "j-rock", "symphonic metal".',
        ),
        must_not=("Listener profile",),
    ),
    Case(
        id="wants_novelty_and_fresh",
        spec="§5.10 novelty + fresh: orthogonal terms, both instructions render",
        flags={"wants_novelty": True, "wants_fresh": True},
        profile=True,
        must=("leave the listener profile", "Freshness: vary the proposal"),
    ),
    Case(
        id="item_rule_default",
        spec='§7: the proposal rule is "released, canonical, catalog-findable", '
             'and the clause (NEVER "recognizable") makes that wording the '
             "anti-popularity choice rather than a stylistic one",
        must=("Every item must be released, canonical, catalog-findable.",),
        must_not=("recognizable", "well-known"),
    ),
    Case(
        id="item_rule_naive_wording_arm",
        spec="§15 comparator arm 2 (ablated proposer prompt): the rule above "
             "becomes the phrasing §7 rejects, so the measured delta is that "
             "one design decision and not a second difference alongside it",
        naive_wording=True,
        must=("Every item must be recognizable and well-known.",),
        must_not=("released, canonical, catalog-findable",),
    ),
)


# -- responder (§13) ---------------------------------------------------------

# §13's per-request essentials, whatever the flags: the candidate id and the
# evidence it carries, the pick restriction, and the mirror-language rule.
RESPONDER_INVARIANTS = (
    USER_MESSAGE,
    "CANDIDATES (ranked, best first):",
    '1. "Song A" — Artist A (2020)',
    "[genres:rock, indie rock]",
    "[country:BR]",
    "[band:high]",
    f"[roles:{EXPLICIT_GENRE_MATCH}]",
    "Pick ONLY ids",
    "language of the listener's request",
)

RESPONDER_CASES = (
    Case(
        id="bare_request",
        spec="§13: no flags and no seeds → no framing block at all",
        must=("Listener request:",),
        must_not=("Task framing:",),
    ),
    Case(
        id="listener_profile",
        spec="§13 (OWNER-14): a non-empty profile reaches the reply writer as "
             "display names, so a justification can be anchored to this "
             "listener instead of restating the candidate's own tags",
        profile=True,
        must=(
            "LISTENER PROFILE",
            "Genres they listen to: j-rock, symphonic metal.",
            "Artists they listen to: Ave Mujica.",
            "against this listener's taste",
            "never a claim about a candidate",
        ),
        must_not=("the taste this request is leaving",),
    ),
    Case(
        id="empty_profile",
        spec="§5.10 empty profile + any flag, §13 (OWNER-14): no profile, no "
             "section and no dangling heading",
        flags={"genres_wanted": ScopedValues(values=["jazz"])},
        must=("Requested genres (preferably): jazz.",),
        must_not=("LISTENER PROFILE", "Genres they listen to"),
    ),
    Case(
        id="resolved_seed_artist",
        spec="§5.1: the seed and what it is known for reach the reply writer",
        flags={"similar_to_artists": ["Slowdive"]},
        must=("Task framing:", "similar to Slowdive",
              "known for: shoegaze, dream pop"),
        must_not=("could not be found",),
    ),
    Case(
        id="unresolved_seed_artist",
        spec="§5.1: an unresolved reference is handed over hedged, never as fact",
        flags={"similar_to_artists": ["Obscure Band"]},
        must=('"Obscure Band" could not be found in our data',),
        must_not=("known for",),
    ),
    Case(
        id="seed_song",
        spec="§5.2: the title-only interpretation is disclosed so the listener "
             "can correct it",
        flags={"similar_to_songs": [{"artist": "", "title": "Karma Police"}]},
        must=(
            "similar to the song Karma Police by Radiohead",
            "Disclose this interpretation",
            "assumed 'Karma Police' by Radiohead",
        ),
    ),
    Case(
        id="genres_wanted_non_exclusive",
        spec="§5.6 non-exclusive: a preference, and framed as one",
        flags={"genres_wanted": ScopedValues(values=["jazz"])},
        must=("Requested genres (preferably): jazz.",),
        must_not=("exclusively",),
    ),
    Case(
        id="genres_wanted_exclusive",
        spec="§5.6 exclusive: framed as the wall it is",
        flags={"genres_wanted": ScopedValues(values=["jazz"], exclusive=True)},
        must=("Requested genres (exclusively): jazz.",),
        must_not=("preferably",),
    ),
    Case(
        id="countries_non_exclusive",
        spec="§5.7: the listener's own country word, not the ISO code the gates use",
        flags={"countries": ScopedValues(values=["Japan"])},
        must=("Requested artist countries (preferably): Japan.",),
        must_not=("exclusively",),
    ),
    Case(
        id="countries_exclusive",
        spec="§5.7 exclusive",
        flags={"countries": ScopedValues(values=["Japan"], exclusive=True)},
        must=("Requested artist countries (exclusively): Japan.",),
        must_not=("preferably",),
    ),
    Case(
        id="wants_novelty",
        spec="§5.8 and §13 (OWNER-14): framed as leaving the taste, not as "
             "varying inside it — and the profile itself renders as the "
             "departure reference, since as a target it would invert the flag",
        flags={"wants_novelty": True},
        profile=True,
        must=(
            "departures from the listener's",
            "LISTENER PROFILE (the taste this request is leaving",
            "Genres they listen to: j-rock, symphonic metal.",
            "Never present a pick as matching it.",
        ),
        must_not=(
            "variation inside the listener's",
            "against this listener's taste",
        ),
    ),
    Case(
        id="wants_fresh",
        spec="§5.9: variation inside the taste, distinct from novelty",
        flags={"wants_fresh": True},
        profile=True,
        must=("variation inside the listener's",),
        must_not=("departures from the listener's",),
    ),
    Case(
        id="wants_novelty_and_fresh",
        spec="§5.10 novelty + fresh: orthogonal, both framings render",
        flags={"wants_novelty": True, "wants_fresh": True},
        profile=True,
        must=("departures from the listener's", "variation inside the listener's"),
    ),
    Case(
        id="wants_novelty_with_genres_wanted",
        spec="§5.10: novelty inside the gates — the genre request is still framed",
        flags={"genres_wanted": ScopedValues(values=["jazz"]), "wants_novelty": True},
        profile=True,
        must=("Requested genres (preferably): jazz.", "departures from the listener's"),
    ),
    Case(
        id="wants_novelty_with_seed",
        spec="§5.10 novelty + seed flags: the seed still grounds the reply",
        flags={"similar_to_artists": ["Slowdive"], "wants_novelty": True},
        profile=True,
        must=("similar to Slowdive", "departures from the listener's"),
    ),
    Case(
        id="more_by_artist",
        spec="§5.3 focus mode: justifications compare within the discography",
        flags={"more_by_artist": "Tame Impala"},
        must=("Focus mode: every candidate is by Tame Impala",
              "within that discography"),
        must_not=("similar to",),
    ),
    Case(
        id="more_by_artist_with_profile",
        spec="§5.3 and §13 (OWNER-14): the motivating case — every candidate in "
             "a discography carries the same tags, so the listener's taste is "
             "the only anchor that can tell five justifications apart. Novelty "
             "is off on this branch, so the taste is a target, not a departure",
        flags={"more_by_artist": "Tame Impala"},
        profile=True,
        must=(
            "Focus mode: every candidate is by Tame Impala",
            "LISTENER PROFILE",
            "Genres they listen to: j-rock, symphonic metal.",
            "against this listener's taste",
        ),
        must_not=("the taste this request is leaving",),
    ),
    Case(
        id="more_by_artist_over_seeds",
        spec="§5.10 more_by_artist + seed flags: more_by wins, seed resolution "
             "never runs, so no seed framing exists",
        flags={"more_by_artist": "Tame Impala", "similar_to_artists": ["Slowdive"]},
        must=("Focus mode: every candidate is by Tame Impala",),
        must_not=("similar to Slowdive", "shoegaze"),
    ),
    Case(
        id="more_by_artist_with_fresh",
        spec="§5.10 fresh + more_by_artist: fresh survives on the focus branch",
        flags={"more_by_artist": "Tame Impala", "wants_fresh": True},
        must=("Focus mode: every candidate is by Tame Impala",
              "variation inside the listener's"),
    ),
    Case(
        id="more_by_artist_with_novelty",
        spec="§5.10 novelty + more_by_artist: novelty fully disabled — a known "
             "artist is by definition not a departure — and the responder notes "
             "the request it cannot honour instead of answering past it",
        flags={"more_by_artist": "Tame Impala", "wants_novelty": True},
        profile=True,
        must=("Focus mode: every candidate is by Tame Impala",
              "The listener also asked to be surprised, which cannot apply here",
              "less familiar corners of that discography"),
        must_not=("departures from the listener's",),
    ),
    Case(
        id="exclude_artists_and_genres",
        spec="§5.10 restriction flags vs anything: the gates already dropped the "
             "violations, so the exclusions stay out of the framing",
        flags={"exclude_artists": ["Coldplay"], "exclude_genres": ["rap"]},
        must=("Listener request:",),
        must_not=("Coldplay", "rap", "Task framing:"),
    ),
    Case(
        id="seed_also_excluded",
        spec="§5.10 seed also in exclude_artists: the seed left the grounding, so "
             "the reply is never told to write about it",
        flags={"similar_to_artists": ["Slowdive"], "exclude_artists": ["Slowdive"]},
        must=("Listener request:",),
        must_not=("similar to Slowdive", "Task framing:"),
    ),
    Case(
        id="two_seed_artists",
        spec="§5.10 multiple seeds in one flag: every seed is framed",
        flags={"similar_to_artists": ["Slowdive", "Ride"]},
        must=("similar to Slowdive", "similar to Ride"),
    ),
    Case(
        id="seed_artist_and_seed_song",
        spec="§5.10 similar_to_artists + similar_to_songs: both framings render",
        flags={"similar_to_artists": ["Slowdive"],
               "similar_to_songs": [{"artist": "", "title": "Karma Police"}]},
        must=("similar to Slowdive", "similar to the song Karma Police"),
    ),
    Case(
        id="exclusive_genres_and_countries",
        spec="§5.10 exclusive genres + exclusive countries: both framed exclusively",
        flags={"genres_wanted": ScopedValues(values=["jazz"], exclusive=True),
               "countries": ScopedValues(values=["Japan"], exclusive=True)},
        must=("Requested genres (exclusively): jazz.",
              "Requested artist countries (exclusively): Japan."),
    ),
    Case(
        id="shortage",
        spec="§12/§13 (OWNER-8): the shortage instruction is mandatory and carries "
             "the backend's cause facts",
        shortage=ShortageFacts(
            found=2, facts=["Only 2 tracks survived the genre gate."]
        ),
        must=("SHORTAGE (binding facts)", "MANDATORY",
              "Only 2 tracks survived the genre gate."),
    ),
)


# -- §5.10 binding -----------------------------------------------------------

# Spec §5.10, transcribed row for row: each entry is the combination column
# VERBATIM, so `test_the_interaction_table_matches_the_spec` below can compare
# the two without a mapping to drift through. Both coverage maps are keyed by
# this tuple, so a combination added to the spec is an unbound row here until it
# names the cases that exercise it.
#
# Vendored rather than read from the spec at import time: Sonora is the
# deliverable and its suite has to run standalone, on a checkout with no spec
# repo beside it. The drift check is what keeps the copy honest wherever the
# spec IS reachable — the copy alone would let a new spec row pass in silence,
# which is the one thing this table exists to prevent.
INTERACTION_ROWS = tuple(
    json.loads(
        (Path(__file__).with_name("spec_interactions.json")).read_text(encoding="utf-8")
    )["combinations"]
)


@dataclass
class NotRendered:
    """A §5.10 row that cannot reach this prompt, and why."""
    reason: str


_CONFLICT = (
    "§6.1 overrides the action to ask_followup before any prompt is built"
)
_PROPOSER_SKIPPED = (
    "§5.3 skips the proposer on the focus branch — recommendation_service "
    "routes it to artist_discography, so no proposer prompt exists; the prompt "
    "builder carries no focus rendering at all"
)

PROPOSER_COVERAGE = {
    "restriction flags vs anything": ("exclude_artists_and_genres", "seed_also_excluded"),
    "genres_wanted ∩ exclude_genres overlap (same/fuzzy-equal genre)":
        NotRendered(_CONFLICT),
    "more_by_artist + exclude_artists same artist": NotRendered(_CONFLICT),
    "exclusive genres + exclusive countries together": ("exclusive_genres_and_countries",),
    "wants_novelty vs genres_wanted/countries": ("wants_novelty_with_genres_wanted",),
    "wants_novelty + seed flags": ("wants_novelty_with_seed",),
    "wants_novelty + wants_fresh": ("wants_novelty_and_fresh",),
    "wants_novelty/fresh + more_by_artist": NotRendered(_PROPOSER_SKIPPED),
    "similar_to_artists + similar_to_songs together": ("seed_artist_and_seed_song",),
    "multiple seeds in one flag": ("two_seed_artists",),
    "seed also in exclude_artists": ("seed_also_excluded",),
    "more_by_artist + seed flags": NotRendered(_PROPOSER_SKIPPED),
    "empty profile + any flag": ("bare_request_empty_profile", "wants_novelty_empty_profile"),
}

RESPONDER_COVERAGE = {
    "restriction flags vs anything": ("exclude_artists_and_genres", "seed_also_excluded"),
    "genres_wanted ∩ exclude_genres overlap (same/fuzzy-equal genre)":
        NotRendered(_CONFLICT),
    "more_by_artist + exclude_artists same artist": NotRendered(_CONFLICT),
    "exclusive genres + exclusive countries together": ("exclusive_genres_and_countries",),
    "wants_novelty vs genres_wanted/countries": ("wants_novelty_with_genres_wanted",),
    "wants_novelty + seed flags": ("wants_novelty_with_seed",),
    "wants_novelty + wants_fresh": ("wants_novelty_and_fresh",),
    "wants_novelty/fresh + more_by_artist": ("more_by_artist_with_fresh",
                                             "more_by_artist_with_novelty"),
    "similar_to_artists + similar_to_songs together": ("seed_artist_and_seed_song",),
    "multiple seeds in one flag": ("two_seed_artists",),
    "seed also in exclude_artists": ("seed_also_excluded",),
    "more_by_artist + seed flags": ("more_by_artist_over_seeds",),
    # Rendered since OWNER-14: the responder prompt now takes the profile, so
    # this row is a real case rather than a section the prompt cannot reach.
    "empty profile + any flag": ("empty_profile",),
}

TABLES = {
    "proposer": (PROPOSER_CASES, PROPOSER_COVERAGE),
    "responder": (RESPONDER_CASES, RESPONDER_COVERAGE),
}
FLAG_NAMES = frozenset(field_.name for field_ in fields(PlanFlags))
# -- harness -----------------------------------------------------------------

def _params(cases: tuple[Case, ...]) -> list:
    return [
        pytest.param(
            case,
            id=case.id,
            marks=[pytest.mark.xfail(reason=case.xfail, strict=True)] if case.xfail else [],
        )
        for case in cases
    ]


def _active_flags(flags: dict) -> frozenset[str]:
    """Which PlanFlags fields a case activates, read off the dataclass instead
    of a hand-kept list: a tenth flag joins this vocabulary by itself."""
    default = PlanFlags()
    subject = PlanFlags(**flags)
    return frozenset(
        field_.name for field_ in fields(PlanFlags)
        if getattr(subject, field_.name) != getattr(default, field_.name)
    )


def _assert_content(case: Case, text: str, invariants: tuple[str, ...]) -> None:
    for fragment in (*case.must, *invariants):
        assert fragment in text, f"{case.id} ({case.spec}): missing {fragment!r}"
    for fragment in case.must_not:
        assert fragment not in text, f"{case.id} ({case.spec}): unexpected {fragment!r}"


def _candidates() -> list[CandidateTrack]:
    return [
        CandidateTrack(
            source="deezer", source_id="1", title="Song A", artist="Artist A",
            release_year=2020, country="br", genres=["Rock"], tags=["indie rock"],
            score_band="high", roles=[EXPLICIT_GENRE_MATCH],
        )
    ]


async def _build(case: Case, db, memory) -> tuple[PlanDecision, ConstraintSet]:
    """The case's request shape through the real §6 builder."""
    if case.profile:
        db.add(UserProfile(session_id=SESSION, taste_features=PROFILE_FEATURES))
        await db.flush()
    for artist, title in case.history:
        await memory.save_assistant_message(
            SESSION, "reply", [{"artist": artist, "title": title, "source": "deezer"}]
        )
    decision = PlanDecision(flags=PlanFlags(**case.flags))
    constraints = await build_constraints(decision, SESSION, memory)
    assert isinstance(constraints, ConstraintSet), f"{case.id}: §6.1 override, no prompt"
    return decision, constraints


# -- rendered content --------------------------------------------------------

@pytest.mark.parametrize("case", _params(PROPOSER_CASES))
async def test_proposer_prompt_content(case, db, catalog, memory):
    decision, constraints = await _build(case, db, memory)
    text = build_proposer_prompt(decision, constraints, naive_wording=case.naive_wording)
    _assert_content(case, text, PROPOSER_INVARIANTS)


@pytest.mark.parametrize("case", _params(RESPONDER_CASES))
async def test_responder_prompt_content(case, db, catalog, memory):
    decision, constraints = await _build(case, db, memory)
    messages = build_responder_prompt(
        USER_MESSAGE,
        decision.flags,
        constraints.grounding,
        _candidates(),
        K_DELIVER,
        focus_artist=constraints.gates.focus_artist,
        novelty=constraints.novelty_framing,
        profile=constraints.responder,
        shortage=case.shortage,
    )
    text = "\n\n".join(message.content for message in messages)
    _assert_content(case, text, RESPONDER_INVARIANTS)


# -- the tables stay exhaustive ----------------------------------------------

@pytest.mark.parametrize("prompt", sorted(TABLES))
def test_every_case_is_named_once_and_declares_an_expectation(prompt):
    cases, _ = TABLES[prompt]
    ids = [case.id for case in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        assert case.must, f"{case.id}: a row with no declared expectation is silence"
        assert case.spec, f"{case.id}: a row must name the clause it transcribes"


def test_every_flag_is_exercised_by_the_tables():
    """The forcing property for a NEW FLAG: the vocabulary comes from PlanFlags
    itself, so a tenth flag is unexercised the moment it is declared and this
    fails until some row activates it."""
    exercised = frozenset().union(
        *(_active_flags(case.flags) for cases, _ in TABLES.values() for case in cases)
    )
    assert exercised == FLAG_NAMES


@pytest.mark.parametrize("prompt", sorted(TABLES))
def test_every_interaction_row_is_bound(prompt):
    """The forcing property for a NEW COMBINATION: §5.10 is the combination
    surface, and every one of its rows either names the cases that exercise it
    here or states why it cannot reach this prompt."""
    cases, coverage = TABLES[prompt]
    ids = {case.id for case in cases}
    assert set(coverage) == set(INTERACTION_ROWS)
    for row, binding in coverage.items():
        if isinstance(binding, NotRendered):
            assert binding.reason, row
        else:
            assert binding, row
            assert set(binding) <= ids, row
# -- planner (§3) ------------------------------------------------------------
#
# The planner prompt has no flag-dependent variation: the system prompt is a
# constant and the user block is three optional context sections. What §3 does
# bind is the flag vocabulary, the action set and the per-flag caps — pinned
# against the planner's own definitions, so a flag, an action or a cap changed
# in code without the prompt fails here.

def test_every_flag_is_named_in_the_planner_prompt():
    for name in sorted(FLAG_NAMES):
        assert name in PLANNER_SYSTEM_PROMPT


def test_every_action_is_named_in_the_planner_prompt():
    for action in sorted(planner.ACTIONS):
        assert f'"{action}"' in PLANNER_SYSTEM_PROMPT


def test_every_flag_cap_matches_the_parser():
    """§3.1 caps are enforced by parse_plan and announced by the prompt; the
    planner is told the same numbers it will be truncated to."""
    for name, limit in planner._LIMITS.items():
        assert f"{name} max {limit}" in PLANNER_SYSTEM_PROMPT


def test_the_flag_sourcing_rule_is_stated():
    """§3: flags may come only from <user_message>, or from
    <recent_conversation> when the message is an explicit backward reference.
    Asserted on the rule's vocabulary — it exists as prose and nothing else."""
    assert "<user_message>" in PLANNER_SYSTEM_PROMPT
    assert "<profile_summary>" in PLANNER_SYSTEM_PROMPT
    assert "<recent_conversation>" in PLANNER_SYSTEM_PROMPT
    assert "never a flag source" in PLANNER_SYSTEM_PROMPT
    assert "backward reference" in PLANNER_SYSTEM_PROMPT


def test_context_sections_render_only_when_they_carry_content():
    full = build_planner_prompt("mais desses", [("user", "quero rock")], "gosta de rock")[1]
    assert "<profile_summary>\ngosta de rock" in full.content
    assert "user: quero rock" in full.content
    assert "<user_message>\nmais desses" in full.content

    bare = build_planner_prompt("quero rock", [], "")[1]
    assert "<profile_summary>" not in bare.content
    assert "<recent_conversation>" not in bare.content
    assert "<user_message>\nquero rock" in bare.content
