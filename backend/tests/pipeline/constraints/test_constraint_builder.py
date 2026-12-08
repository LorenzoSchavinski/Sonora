"""Constraint builder invariants plus the recommend-route wiring, with every
catalog and Last.fm/Deezer contract faked at the constraints modules' import sites."""
import asyncio
import json
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.api import recommendations
from app.catalog.mb_lookup import MusicBrainzUnavailable
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key, track_key
from app.llm.prompts import responder_prompt
from app.llm.prompts.proposer_prompt import build_proposer_prompt
from app.models.conversation import Conversation
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.services import shortage_causes
from app.services.constraints import ConflictOverride, ConstraintSet, build_constraints
from app.services.constraints import builder, hints, pending_conflict, seed_resolution
from app.services.constraints.builder import song_block_keys
from app.services.constraints.pending_conflict import AvoidConflict
from app.services.constraints.model import (
    HintList,
    RankerContext,
    ResolvedArtist,
    ResolvedSong,
)
from app.services.memory_service import MemoryService
from app.services import reply_text
from app.services.planner import PlanDecision, PlanFlags, ScopedValues
from app.services.request_telemetry import RequestRecord
from tests._profile_helpers import delivered_reply, ensure_user

SESSION = "cb-session"


@pytest.fixture(autouse=True)
async def _user(db):
    await ensure_user(db, SESSION)


async def _pid(memory, **fields) -> int:
    """A UserProfile row for this session, id used everywhere ownership is keyed."""
    profile = UserProfile(user_id=SESSION, **fields)
    memory.db.add(profile)
    await memory.db.flush()
    return profile.id


def _decision(**flag_overrides) -> PlanDecision:
    return PlanDecision(flags=PlanFlags(**flag_overrides))


def _artist_row(name, artist_id=1, genres=(), tags=(), country=None) -> dict:
    return {
        "artist_id": artist_id, "mbid": f"mb-{artist_id}", "name": name,
        "genres": list(genres), "tags": list(tags),
        "country_code": country, "comment": None,
    }


def _candidate(artist: str, title: str) -> CandidateTrack:
    """The batch a gate test is bound to, since the gates judge a population
    rather than a lone credit."""
    return CandidateTrack(
        source="deezer", source_id=f"{artist}:{title}", title=title, artist=artist
    )


def _recording_row(title, artist_name, artist_id=1, genres=(), tags=()) -> dict:
    return {
        "recording_id": 100 + artist_id, "mbid": f"mb-rec-{artist_id}",
        "title": title, "artist_name": artist_name, "artist_id": artist_id,
        "genres": list(genres), "tags": list(tags),
    }


class FakeCatalog:
    """In-memory lookup tables keyed by lowercased query, plus call counters."""
    def __init__(self):
        self.artists: dict[str, dict] = {}
        self.recordings: dict[str, dict] = {}
        self.lastfm_tags: dict[str, list[str]] = {}
        self.track_tags: dict[str, list[str]] = {}
        self.bios: dict[str, str] = {}
        self.discogs_info: dict[str, dict] = {}
        self.neighbors: list[dict] = []
        self.relationships: list[str] = []
        self.similar: list[str] = []
        self.related: list[str] = []
        self.calls: Counter = Counter()


@pytest.fixture
def catalog(monkeypatch) -> FakeCatalog:
    fake = FakeCatalog()

    async def resolve_artist(name):
        fake.calls["resolve_artist"] += 1
        return fake.artists.get(name.lower())

    async def resolve_recording(title, artist=None):
        fake.calls["resolve_recording"] += 1
        return fake.recordings.get(title.lower())

    async def artist_top_tags(artist):
        fake.calls["artist_top_tags"] += 1
        return fake.lastfm_tags.get(artist.lower(), [])

    async def track_top_tags(title, artist):
        fake.calls["track_top_tags"] += 1
        return fake.track_tags.get(title.lower(), [])

    async def artist_bio(artist):
        fake.calls["artist_bio"] += 1
        return fake.bios.get(artist.lower())

    async def artist_info(artist):
        fake.calls["artist_info"] += 1
        return fake.discogs_info.get(artist.lower())

    async def artist_tag_neighbors(artist_id, min_shared=2, limit=12):
        return fake.neighbors

    async def artist_relationships(artist_id, limit=10):
        return fake.relationships

    async def similar_artists(artist, limit=10):
        fake.calls["similar_artists"] += 1
        return fake.similar

    async def related_artists(artist, limit=10):
        return fake.related

    monkeypatch.setattr(seed_resolution, "resolve_artist", resolve_artist)
    monkeypatch.setattr(seed_resolution, "resolve_recording", resolve_recording)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", artist_top_tags)
    monkeypatch.setattr(seed_resolution, "track_top_tags", track_top_tags)
    monkeypatch.setattr(seed_resolution, "artist_bio", artist_bio)
    # Discogs is the other bio/members source; unstubbed, an ambient DISCOGS_TOKEN would hit the live API.
    monkeypatch.setattr(seed_resolution, "artist_info", artist_info)
    # Last.fm's presence is read from config and gates both the song rescue and
    # the track-tag fill, so no ambient .env decides whether the stubs run.
    monkeypatch.setattr(seed_resolution, "lastfm_enabled", lambda: True)
    monkeypatch.setattr(hints, "artist_tag_neighbors", artist_tag_neighbors)
    monkeypatch.setattr(hints, "artist_relationships", artist_relationships)
    monkeypatch.setattr(hints, "similar_artists", similar_artists)
    monkeypatch.setattr(hints, "related_artists", related_artists)
    return fake


@pytest.fixture
def memory(db) -> MemoryService:
    return MemoryService(db)


@pytest.fixture(autouse=True)
def no_pending_conflict():
    """The pending avoid question is process-local, so no test inherits one."""
    pending_conflict._pending.clear()


AVOID_FEATURES = '{"avoid": ["pagode", "sertanejo"]}'
PAGODE_CONFLICT = AvoidConflict(
    ("pagode",), PlanFlags(genres_wanted=ScopedValues(values=["pagode"])), "quero pagode"
)
# A bare yes: no flags, and the planner judges it agrees to the pending question.
CONFIRMS = PlanDecision(action="chitchat", confirms_pending=True)


# -- conflicts -------------------------------------------------------------

async def test_canonical_artist_conflict_overrides(catalog, memory):
    """"Beatles" and "The Beatles" resolve to the same MB artist → conflict."""
    catalog.artists["beatles"] = _artist_row("The Beatles", 1)
    catalog.artists["the beatles"] = _artist_row("The Beatles", 1)
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(more_by_artist="Beatles", exclude_artists=["The Beatles"]),
        profile_id, memory,
    )
    assert isinstance(out, ConflictOverride)
    assert out.reason == "artist_conflict"
    assert out.followup_question == reply_text.text("conflict_artist", "en").format(
        artist="Beatles"
    )


async def test_an_artist_conflict_asks_in_the_profiles_language(catalog, memory):
    catalog.artists["beatles"] = _artist_row("The Beatles", 1)
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(more_by_artist="Beatles", exclude_artists=["Beatles"]),
        profile_id, memory, language="pt-BR",
    )
    assert isinstance(out, ConflictOverride)
    assert out.followup_question == reply_text.text("conflict_artist", "pt-BR").format(
        artist="Beatles"
    )


async def test_cross_script_artist_conflict_overrides(catalog, memory):
    """MB canonicalizes the focus to native script while the exclusion stays
    romanized, so only the alias comparison catches the conflict."""
    catalog.artists["tokyoてふてふ"] = _artist_row("TOKYOてふてふ", 1)
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(more_by_artist="TOKYOてふてふ", exclude_artists=["Tokyo Tefutefu"]),
        profile_id, memory,
    )
    assert isinstance(out, ConflictOverride)
    assert out.reason == "artist_conflict"


async def test_fuzzy_genre_conflict_overrides(catalog, memory):
    """metalcore against metal is stem-Jaccard >= 0.5, so it conflicts."""
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(
            genres_wanted=ScopedValues(values=["metalcore"]),
            exclude_genres=["metal"],
        ),
        profile_id, memory,
    )
    assert isinstance(out, ConflictOverride)
    assert out.reason == "genre_conflict"
    assert out.followup_question == reply_text.text("conflict_genre", "en").format(
        genre="metalcore"
    )


async def test_avoid_conflict_asks_before_any_lookup(db, catalog, memory):
    """Avoided wanted genres get one question in the profile's language, naming every term
    in profile order, before any external call; the override carries the terms to hold."""
    profile = UserProfile(user_id=SESSION, taste_features=AVOID_FEATURES)
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    catalog.artists["radiohead"] = _artist_row("Radiohead", 3)
    catalog.similar = ["Muse"]
    decision = _decision(
        similar_to_artists=["Radiohead"],
        genres_wanted=ScopedValues(values=["sertanejo", "pagode"]),
    )
    out = await build_constraints(decision, profile_id, memory, language="pt-BR")
    assert isinstance(out, ConflictOverride)
    assert out.reason == "avoid_conflict"
    assert out.followup_question == reply_text.text("conflict_avoid", "pt-BR").format(
        terms="pagode e sertanejo"
    )
    assert catalog.calls["resolve_artist"] == 0
    assert catalog.calls["similar_artists"] == 0
    assert out.avoid_terms == ("pagode", "sertanejo")

    profile.taste_features = '{"avoid": ["TOKYOてふてふ"]}'
    await db.flush()
    alias = await build_constraints(
        _decision(similar_to_artists=["Tokyo Tefutefu"]), profile_id, memory
    )
    assert isinstance(alias, ConflictOverride)
    assert alias.avoid_terms == ("TOKYOてふてふ",)


async def test_a_lifted_avoid_term_leaves_the_rest_gating(db, catalog, memory):
    """The confirmed term alone leaves the gate and the recent changes for this turn."""
    features = json.loads(AVOID_FEATURES) | {"genres": ["samba"]}
    profile_id = await _store_profile(db, json.dumps(features))
    await _proposal(
        db, profile_id, "chat", "accepted", "+ avoid: pagode", datetime.now(timezone.utc),
        {"added": [], "removed": [], "features": {"avoid": {"add": ["pagode"], "remove": []}}},
    )
    decision = _decision(genres_wanted=ScopedValues(values=["pagode"]))

    out = await build_constraints(decision, profile_id, memory, lifted_avoid=frozenset({"pagode"}))

    assert isinstance(out, ConstraintSet)
    assert out.gates.avoid == ["sertanejo"]
    assert out.ranker.target_genres == ["pagode"]
    assert "now avoids: pagode" not in out.proposer.recent_changes


async def test_no_conflict_composes_a_constraint_set(catalog, memory):
    """Distinct artists and genres pass through, and a below-threshold genre
    pair (jazz vs rock, stem-Jaccard under the conflict bar) composes rather
    than triggering a conflict override."""
    profile_id = await _pid(memory)
    below_threshold = await build_constraints(
        _decision(genres_wanted=ScopedValues(values=["jazz"]), exclude_genres=["rock"]),
        profile_id, memory,
    )
    assert isinstance(below_threshold, ConstraintSet)
    assert below_threshold.ranker.target_genres == ["jazz"]
    assert below_threshold.gates.exclude_genres == ["rock"]
    assert below_threshold.ranker.exclude_genres_active is True
    assert below_threshold.gates.genre_gate is None  # non-exclusive → no gate

    out = await build_constraints(
        _decision(
            more_by_artist="Tame Impala",
            exclude_artists=["Coldplay"],
            genres_wanted=ScopedValues(values=["rock"]),
            exclude_genres=["rap"],
        ),
        profile_id, memory,
    )
    assert isinstance(out, ConstraintSet)
    assert out.gates.focus_artist is not None
    assert out.gates.focus_artist.name == "Tame Impala"
    assert "coldplay" in out.gates.artist_blocks
    assert out.ranker.target_genres == ["rock"]
    assert out.gates.exclude_genres == ["rap"]


async def test_seed_in_exclude_is_not_a_conflict(catalog, memory):
    """Exclusion wins: the seed leaves the grounding and nothing overrides."""
    catalog.artists["coldplay"] = _artist_row("Coldplay", 2)
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_artists=["Coldplay"], exclude_artists=["Coldplay"]),
        profile_id, memory,
    )
    assert isinstance(out, ConstraintSet)
    assert out.grounding.seed_artists == []
    assert "coldplay" in out.gates.artist_blocks


# -- precedence ------------------------------------------------------------

async def test_target_genre_precedence(db, catalog, memory):
    """Explicit targets > song tags > artist genres > profile genres."""
    profile = UserProfile(
        user_id=SESSION,
        taste_features='{"genres": ["profile genre"]}',
    )
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    catalog.artists["slowdive"] = _artist_row("Slowdive", 4, genres=["shoegaze"], tags=["dream pop"])
    catalog.recordings["karma police"] = _recording_row(
        "Karma Police", "Radiohead", 3, genres=["art rock"], tags=["alternative"]
    )
    seeds = {"similar_to_artists": ["Slowdive"],
             "similar_to_songs": [{"artist": "", "title": "Karma Police"}]}

    full = await build_constraints(
        _decision(**seeds, genres_wanted=ScopedValues(values=["jazz"])), profile_id, memory
    )
    assert full.ranker.target_genres == ["jazz"]

    songs = await build_constraints(_decision(**seeds), profile_id, memory)
    assert songs.ranker.target_genres == ["art rock", "alternative"]

    artists = await build_constraints(
        _decision(similar_to_artists=["Slowdive"]), profile_id, memory
    )
    assert artists.ranker.target_genres == ["shoegaze", "dream pop"]
    for result in (full, songs, artists):
        assert "profile genre" not in result.ranker.target_genres


async def test_multi_seed_union_grounding_and_blocks(catalog, memory):
    catalog.artists["slowdive"] = _artist_row("Slowdive", 4, genres=["shoegaze"])
    catalog.artists["ride"] = _artist_row("Ride", 5, genres=["shoegaze", "britpop"])
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_artists=["Slowdive", "Ride"]), profile_id, memory
    )
    assert [a.canonical_name for a in out.grounding.seed_artists] == ["Slowdive", "Ride"]
    assert out.ranker.target_genres == ["shoegaze", "britpop"]
    assert {"slowdive", "ride"} <= out.gates.artist_blocks


async def test_seed_block_registers_both_spellings(catalog, memory):
    """Seed folding blocks the seed under MB's canonical name and the planner's
    own string. Registering only the canonical one would leave the romanized
    credit to the alias path, which declines as soon as a second
    native spelling contests the romanization — and the seed would come back as
    its own recommendation."""
    catalog.artists["yorushika"] = _artist_row("ヨルシカ", 3)
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_artists=["Yorushika"]), profile_id, memory
    )
    assert {
        normalize_dedup_key("Yorushika"), normalize_dedup_key("ヨルシカ")
    } <= out.gates.artist_blocks
    # Exact keys, so the block holds whatever else the batch contains.
    gates = out.gates.for_batch([_candidate("Yorushika", "Say It Ain't So")])
    assert gates.blocks_artist("Yorushika")


async def test_more_by_artist_branch(catalog, memory):
    """Seed resolution is skipped, the focus is set and gets a bio, restriction
    gates apply, and novelty is disabled while wants_fresh survives."""
    catalog.artists["tame impala"] = _artist_row("Tame Impala", 6, genres=["psychedelic rock"])
    catalog.bios["tame impala"] = "Kevin Parker's project."
    # Exposure record so the freshness guard lets fresh through.
    profile_id = await _pid(memory)
    await delivered_reply(
        memory.db, profile_id, [{"title": "T", "artist": "A", "source": "deezer"}]
    )
    out = await build_constraints(
        _decision(
            more_by_artist="Tame Impala",
            similar_to_artists=["Radiohead"],
            similar_to_songs=[{"artist": "", "title": "Karma Police"}],
            genres_wanted=ScopedValues(values=["psych rock"], exclusive=True),
            wants_novelty=True,
            wants_fresh=True,
        ),
        profile_id, memory,
    )
    assert isinstance(out, ConstraintSet)
    # similar_to_* resolvers never ran: one resolve_artist call for the focus.
    assert catalog.calls["resolve_recording"] == 0
    assert catalog.calls["resolve_artist"] == 1
    assert out.gates.focus_artist is not None
    assert out.gates.focus_artist.canonical_name == "Tame Impala"
    assert out.gates.focus_artist.bio == "Kevin Parker's project."
    assert out.grounding.seed_artists == []
    assert out.grounding.seed_songs == []
    assert out.grounding.hints == []
    assert out.gates.artist_blocks == set()  # no seed folding on this branch
    assert out.gates.genre_gate == ["psych rock"]  # restriction gates still bind
    assert out.ranker.novelty is False
    assert out.ranker.fresh is True
    assert out.proposer.fresh_instruction is True


# -- seed-song track blocks ------------------------------------------------

async def test_resolved_seed_song_blocks_its_canonical_key_but_not_the_artist(
    catalog, memory
):
    """Only seed artists and exclusions block the artist; the resolved song
    itself blocks its canonical (artist, title) key."""
    catalog.recordings["bohemian rhapsody"] = _recording_row(
        "Bohemian Rhapsody", "Queen", 7, genres=["rock"]
    )
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "Queen", "title": "Bohemian Rhapsody"}]),
        profile_id, memory,
    )
    assert "queen" not in out.gates.artist_blocks

    resolved = await build_constraints(
        _decision(similar_to_songs=[{"artist": "", "title": "bohemian rhapsody"}]),
        profile_id, memory,
    )
    assert resolved.gates.track_blocks == {("queen", "bohemian rhapsody")}


def test_song_block_keys_carry_both_spellings():
    """The shared key builder: canonical pair plus the planner's pair, collapsed
    to one when unresolved and empty for a title-only seed."""
    resolved = ResolvedSong(
        query_artist="Yorushika", query_title="Hatsukoi", resolved=True,
        canonical_title="初恋", artist_name="ヨルシカ",
    )
    unresolved = ResolvedSong(
        query_artist="Duster", query_title="Sub Rosa (Live)", resolved=False
    )
    title_only = ResolvedSong(
        query_artist=None, query_title="Unknown Song", resolved=False
    )

    assert song_block_keys(resolved) == [
        track_key("ヨルシカ", "初恋"), track_key("Yorushika", "Hatsukoi")
    ]
    assert song_block_keys(unresolved) == [track_key("Duster", "Sub Rosa")]
    assert song_block_keys(title_only) == []


async def test_seed_song_block_catches_the_romanized_credit(catalog, memory):
    """The block key is MB's native-script credit while the catalog offers the
    track under the romanized one."""
    catalog.recordings["misery"] = _recording_row("Misery", "TOKYOてふてふ", 1)
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "", "title": "Misery"}]),
        profile_id, memory,
    )
    # Cross-script membership is judged against the batch being gated, so the
    # candidates are declared before they are tested.
    gates = out.gates.for_batch(
        [_candidate("Tokyo Tefutefu", "Misery"), _candidate("Yorushika", "Misery")]
    )
    assert gates.blocks_track("Tokyo Tefutefu", "Misery")
    assert not gates.blocks_track("Yorushika", "Misery")


# -- ranker context --------------------------------------------------------

async def test_ranker_context_carries_profile_and_exposure(db, catalog, memory):
    profile = UserProfile(
        user_id=SESSION,
        taste_features='{"genres": ["Shoegaze"], "artists_core": ["Slowdive"]}',
    )
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    await delivered_reply(
        db,
        profile_id,
        [{"title": "Alison", "artist": "Slowdive", "source": "deezer",
          "genres": ["Shoegaze"]}],
    )
    out = await build_constraints(
        _decision(genres_wanted=ScopedValues(values=["jazz"])), profile_id, memory
    )
    assert out.ranker_context == RankerContext(
        profile_genres=["shoegaze"],
        core_artist_keys={"slowdive"},
        artist_exposure={"slowdive": 1},
        genre_exposure={"shoegaze": 1},
        genres_wanted_active=True,
    )


# -- phase-2 Last.fm gap-fill ----------------------------------------------

async def test_song_tag_vector_folds_lastfm_track_tags(catalog, memory):
    """The tag vector is MB recording tags plus Last.fm track tags, deduped, and
    the folded vector feeds target-genre precedence in that order."""
    catalog.recordings["karma police"] = _recording_row(
        "Karma Police", "Radiohead", 3, genres=["art rock"]
    )
    catalog.track_tags["karma police"] = ["melancholic", "art rock"]
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "", "title": "Karma Police"}]),
        profile_id, memory,
    )
    assert out.grounding.seed_songs[0].tag_vector == ["art rock", "melancholic"]
    assert out.ranker.target_genres == ["art rock", "melancholic"]


async def test_seed_bio_gap_filled_but_not_for_excludes(catalog, memory):
    catalog.artists["radiohead"] = _artist_row("Radiohead", 3, genres=["art rock"])
    catalog.bios["radiohead"] = "English rock band."
    catalog.bios["coldplay"] = "Must not be fetched."
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_artists=["Radiohead"], exclude_artists=["Coldplay"]),
        profile_id, memory,
    )
    assert out.grounding.seed_artists[0].bio == "English rock band."
    assert catalog.calls["artist_bio"] == 1  # seeds only, never excludes


# -- degrade ---------------------------------------------------------------

async def test_phase2_is_not_starved_by_a_hung_phase1(catalog, memory, monkeypatch):
    """Each fan-out gets the guard in full with no shared per-request deadline,
    so a seed that resolved still gets its hints."""
    catalog.artists["radiohead"] = _artist_row("Radiohead", 3, genres=["art rock"])

    async def resolve_artist(name):
        if name == "Slow Band":
            await asyncio.sleep(30)
        return catalog.artists.get(name.lower())

    async def similar_artists(artist, limit=10):
        return ["Muse"]

    async def no_discogs(name):
        return None

    monkeypatch.setattr(seed_resolution, "resolve_artist", resolve_artist)
    monkeypatch.setattr(seed_resolution, "artist_info", no_discogs)
    monkeypatch.setattr(hints, "similar_artists", similar_artists)
    monkeypatch.setattr(builder, "_HANG_GUARD_S", 0.05)

    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_artists=["Radiohead", "Slow Band"]), profile_id, memory
    )

    assert "builder_timeout" in out.degraded  # phase 1 really did hang
    assert "Muse" in [name for hint in out.grounding.hints for name in hint.names]


async def test_hung_seed_artist_reads_as_never_looked_up(
    catalog, memory, monkeypatch
):
    """A seed whose lookup the guard cancelled carries the same `lookup_failed`
    signal a raising lookup does, since unresolved alone renders as "could not
    be found"."""
    async def hanging_resolve_artist(name):
        await asyncio.sleep(30)
        return _artist_row(name)

    monkeypatch.setattr(seed_resolution, "resolve_artist", hanging_resolve_artist)
    monkeypatch.setattr(builder, "_HANG_GUARD_S", 0.05)

    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_artists=["Björk"]), profile_id, memory
    )
    seed = out.grounding.seed_artists[0]
    assert seed.resolved is False
    assert seed.lookup_failed is True
    assert "builder_timeout" in out.degraded  # telemetry still tells the two apart
    assert shortage_causes.failed_lookup_count(out) == 1
    # Every seed timed out and none resolved: the request was never grounded.
    assert shortage_causes.resolution_outage(out) is True
    line = responder_prompt._seed_artist_lines(out.grounding.seed_artists)[0]
    assert "could not be looked up" in line
    assert "could not be found" not in line


async def test_genuinely_unknown_seed_is_not_flagged_as_a_lookup_failure(
    catalog, memory
):
    """MB answered and simply has no such artist, which does earn the not-found
    wording. Also the kept home for the unresolved-seed degraded note and bare
    name, since the audit's redundancy call for that test missed that nothing
    else here still pins them once test_every_grounding_source_... is cut."""
    profile_id = await _pid(memory)
    out = await build_constraints(
        _decision(similar_to_artists=["Obscure Band"]), profile_id, memory
    )
    assert isinstance(out, ConstraintSet)  # never silently empty
    seed = out.grounding.seed_artists[0]
    assert seed.resolved is False
    assert seed.name == "Obscure Band"
    assert seed.lookup_failed is False
    assert "seed_unresolved:Obscure Band" in out.degraded
    assert shortage_causes.failed_lookup_count(out) == 0
    assert shortage_causes.resolution_outage(out) is False
    line = responder_prompt._seed_artist_lines(out.grounding.seed_artists)[0]
    assert "could not be found in our data" in line


# -- countries -------------------------------------------------------------

async def test_country_variants_map_to_iso_and_unmappable_ones_are_dropped(catalog, memory):
    profile_id = await _pid(memory)
    mapped = await build_constraints(
        _decision(countries=ScopedValues(values=["japan", "Japão", "JP"])),
        profile_id, memory,
    )
    assert mapped.ranker.target_countries == ["JP"]
    assert mapped.degraded == []

    # "ZZ" is 2-letter but not an assigned ISO code, so passthrough rejects it.
    out = await build_constraints(
        _decision(countries=ScopedValues(values=["Atlantis", "ZZ"], exclusive=True)),
        profile_id, memory,
    )
    assert out.ranker.target_countries == []
    assert "country_dropped:Atlantis" in out.degraded
    assert "country_dropped:ZZ" in out.degraded
    # Every value dropped, so the exclusive gate degrades to inactive.
    assert out.gates.country_gate is None
    assert out.ranker.exclusive_countries is False


# -- hints -----------------------------------------------------------------

async def test_hints_filter_blocks_and_carry_trust(db, catalog, memory):
    catalog.artists["radiohead"] = _artist_row("Radiohead", 3, genres=["art rock"])
    catalog.neighbors = [
        {"name": "Coldplay", "artist_id": 9, "overlap": 3},   # excluded → filtered
        {"name": "Radiohead", "artist_id": 3, "overlap": 5},  # seed itself → filtered
        {"name": "Muse", "artist_id": 10, "overlap": 3},
        {"name": "Sigur Rós", "artist_id": 11, "overlap": 2},
    ]
    catalog.similar = ["Muse", "Portishead"]  # Muse dedups into the MB list
    profile_id = await _pid(memory)
    # A track-keyed blocklist entry for Muse must not filter artist hints.
    await memory.add_seen_tracks(profile_id, [{"title": "Hysteria", "artist": "Muse"}])

    out = await build_constraints(
        _decision(similar_to_artists=["Radiohead"], exclude_artists=["Coldplay"]),
        profile_id, memory,
    )
    assert all(h.trust == "low" for h in out.grounding.hints)
    names = [name for h in out.grounding.hints for name in h.names]
    assert "Coldplay" not in names
    assert "Radiohead" not in names
    assert "Muse" in names
    assert names.count("Muse") == 1  # cross-source dedup keeps one listing
    assert "Portishead" in names


async def test_hint_shuffle_is_seeded_and_session_stable(monkeypatch):
    names = [f"Artist {i}" for i in range(10)]

    async def neighbors(artist_id, min_shared=2, limit=12):
        return [{"name": n, "artist_id": i, "overlap": 2} for i, n in enumerate(names)]

    async def empty(*args, **kwargs):
        return []

    monkeypatch.setattr(hints, "artist_tag_neighbors", neighbors)
    monkeypatch.setattr(hints, "artist_relationships", empty)
    monkeypatch.setattr(hints, "similar_artists", empty)
    monkeypatch.setattr(hints, "related_artists", empty)
    seed = ResolvedArtist(query="X", resolved=True, artist_id=1, canonical_name="X")

    guard = builder._HANG_GUARD_S
    first = await hints.gather_hints([seed], 1, set(), [], hang_guard_s=guard)
    second = await hints.gather_hints([seed], 1, set(), [], hang_guard_s=guard)
    other = await hints.gather_hints([seed], 2, set(), [], hang_guard_s=guard)

    assert first[0].names == second[0].names        # deterministic per session
    assert sorted(first[0].names) == sorted(names)  # membership survives
    assert other[0].names != first[0].names         # differs across seeds


# -- proposer directives ---------------------------------------------------

async def test_proposer_directives_restate_exclusions_and_blocklist(catalog, memory):
    profile_id = await _pid(memory)
    await memory.add_seen_tracks(profile_id, [{"title": "Seen Song", "artist": "Seen Artist"}])
    out = await build_constraints(
        _decision(exclude_artists=["Coldplay"], exclude_genres=["rap"]),
        profile_id, memory,
    )
    assert out.proposer.desired_count == 30
    assert ("seen artist", "seen song") in out.proposer.active_blocklist
    assert out.gates.exclude_genres == ["rap"]
    assert "coldplay" in out.gates.artist_blocks


# -- proposer profile grounding --------------------------------------------
# Asserted on the rendered prompt rather than the directives, since a populated
# field alone does not rule out a prompt that grounds the proposal in nothing.

PROFILE_FEATURES = (
    '{"genres": ["J-Rock", "Symphonic Metal"], "artists_core": ["Ave Mujica"], '
    '"instruments": ["guitar"], "avoid": ["pagode"]}'
)


async def _store_profile(db, features: str = PROFILE_FEATURES) -> int:
    profile = UserProfile(user_id=SESSION, taste_features=features)
    db.add(profile)
    await db.flush()
    return profile.id


async def test_bare_request_grounds_the_proposer_in_the_profile(db, catalog, memory):
    """With every flag empty nothing but the profile can ground the turn, and
    the ranker scores it on the profile alone. With no profile stored at all,
    the section disappears rather than rendering empty."""
    profile_id = await _store_profile(db)
    decision = _decision()
    out = await build_constraints(decision, profile_id, memory)
    assert out.proposer.profile_genres == ["j-rock", "symphonic metal"]
    assert out.proposer.profile_core_artists == ["Ave Mujica"]
    assert out.proposer.profile_instruments == ["guitar"]
    # The profile's durable rejection reaches the gates on every branch.
    assert out.gates.avoid == ["pagode"]

    text = build_proposer_prompt(decision, out)
    assert "ground the proposal in the explicit intent and the listener profile" in text
    assert "use explicit intent only" not in text
    assert 'genres they listen to: "j-rock", "symphonic metal"' in text
    assert 'instruments in the music they listen to: "guitar"' in text
    assert 'artists they already listen to: "Ave Mujica"' in text
    assert "a reference point, not a target" in text

    empty_decision = _decision()
    empty_out = await build_constraints(empty_decision, 999999, memory)
    assert empty_out.proposer.profile_genres == []
    empty_text = build_proposer_prompt(empty_decision, empty_out)
    assert "Listener profile" not in empty_text
    assert "genres they listen to" not in empty_text
    assert "Retrieval: no seed context is available; use explicit intent only." in empty_text


async def _proposal(
    db, profile_id: int, kind: str, status: str, summary: str, at: datetime, diff=None
) -> None:
    db.add(
        ProfileProposal(
            profile_id=profile_id, kind=kind, status=status, values="{}", expected_version=1,
            summary=summary, diff=json.dumps(diff) if diff else None, resolved_at=at,
        )
    )
    await db.flush()


async def test_accepted_changes_ride_with_the_profile_until_a_rewrite_folds_them(
    db, catalog, memory
):
    """A chat proposal or a hand edit moves display_text and the taste lists, so its summary
    lines and its spelled-out list moves reach the proposer beside the lagging profile."""
    profile_id = await _store_profile(db)
    assert (await build_constraints(_decision(), profile_id, memory)).proposer.recent_changes == []

    now = datetime.now(timezone.utc)
    await _proposal(db, profile_id, "chat", "accepted", "+ old", now - timedelta(days=2), {"added": ["old"], "removed": []})
    await _proposal(db, profile_id, "rewrite", "applied", "rewritten", now - timedelta(days=1))
    await _proposal(
        db, profile_id, "chat", "accepted", "+ jazz\n- rock\n+ avoid: pagode", now,
        {
            "added": ["jazz"], "removed": ["rock"],
            "features": {"genres": {"add": ["jazz"], "remove": []}, "avoid": {"add": ["pagode"], "remove": []}},
        },
    )
    await _proposal(
        db, profile_id, "chat", "accepted", "+ Strong preference against pagode\n+ avoid: pagode", now,
        {
            "added": ["Strong preference against pagode"], "removed": [],
            "features": {"avoid": {"add": ["pagode"], "remove": []}},
        },
    )
    await _proposal(
        db, profile_id, "edit", "accepted", "+ blues\n+ genres: blues", now,
        {"added": ["blues"], "removed": [], "features": {"genres": {"add": ["blues"], "remove": []}}},
    )
    await _proposal(db, profile_id, "chat", "rejected", "+ pagode", now, {"added": ["pagode"], "removed": []})

    out = await build_constraints(_decision(), profile_id, memory)
    assert out.proposer.recent_changes == [
        "+ jazz", "- rock", "now likes genre: jazz",
        "+ Strong preference against pagode",
        "+ blues", "now likes genre: blues",
    ]

    novelty_out = await build_constraints(_decision(wants_novelty=True), profile_id, memory)
    assert novelty_out.proposer.recent_changes == []


async def test_unresolved_seeds_fall_back_to_the_profile(db, catalog, memory, monkeypatch):
    """With every seed confirmed missing and nothing else grounding the turn, the
    proposer proceeds profile-grounded rather than ungrounded."""
    profile_id = await _store_profile(db)
    decision = _decision(similar_to_artists=["Obscure Band"])
    out = await build_constraints(decision, profile_id, memory)
    assert out.proposer.profile_grounded_only is True
    assert out.proposer.profile_genres == ["j-rock", "symphonic metal"]

    text = build_proposer_prompt(decision, out)
    assert "could not be resolved" in text
    assert 'genres they listen to: "j-rock", "symphonic metal"' in text
    assert "The seeds above lead" not in text

    async def mb_down(name):
        raise MusicBrainzUnavailable("musicbrainz pool unavailable")

    monkeypatch.setattr(seed_resolution, "resolve_artist", mb_down)
    failed = await build_constraints(decision, profile_id, memory)
    assert failed.proposer.profile_grounded_only is False
    failed_text = build_proposer_prompt(decision, failed)
    assert 'Artist similarity: find stylistic neighbors of "Obscure Band"' in failed_text
    assert '"Obscure Band" [unresolved; lookup failed]' in failed_text


async def test_novelty_departure_and_exclusive_gate_both_keep_the_profile_subordinate(
    db, catalog, memory
):
    """Novelty means leaving the profile, so the same genres reach the
    proposer as departure lists and never as taste to propose within. The
    no-dilution rule under an exclusive genre gate governs the ranker's
    scoring, not the prompt: the proposer still needs the taste to propose
    this listener's kind of jazz, with the gate stated as dominant so
    drifting cannot empty the pool."""
    profile_id = await _store_profile(db)
    decision = _decision(wants_novelty=True)
    out = await build_constraints(decision, profile_id, memory)
    assert out.proposer.profile_genres == []
    assert out.proposer.profile_core_artists == []
    assert out.proposer.novelty_profile_genres == ["j-rock", "symphonic metal"]

    text = build_proposer_prompt(decision, out)
    assert 'Novelty profile genres to depart from: "j-rock", "symphonic metal".' in text
    assert 'core artists; never propose them: "Ave Mujica".' in text
    assert "leave the listener profile and seek a different musical area" in text
    assert "Listener profile" not in text
    assert "Propose tracks that fit this taste" not in text

    gate_decision = _decision(genres_wanted=ScopedValues(values=["jazz"], exclusive=True))
    gate_out = await build_constraints(gate_decision, profile_id, memory)
    assert gate_out.proposer.profile_genres == ["j-rock", "symphonic metal"]
    assert gate_out.proposer.profile_core_artists == ["Ave Mujica"]
    assert gate_out.gates.genre_gate == ["jazz"]
    assert gate_out.ranker.exclusive_genres is True

    gate_text = build_proposer_prompt(gate_decision, gate_out)
    assert 'Exclusive genre gate: keep proposals within "jazz"' in gate_text
    assert 'genres they listen to: "j-rock", "symphonic metal"' in gate_text
    assert "The exclusive gate below overrides this taste" in gate_text
    assert "Never leave the gate to stay closer to the taste." in gate_text


# -- fresh guard -----------------------------------------------------------

@pytest.mark.parametrize(
    "has_exposure,expected_ranker_fresh",
    [
        pytest.param(False, False, id="without_exposure_is_instruction_only"),
        pytest.param(True, True, id="with_exposure_enables_both"),
    ],
)
async def test_fresh_guard(catalog, memory, has_exposure, expected_ranker_fresh):
    profile_id = await _pid(memory)
    if has_exposure:
        await delivered_reply(
            memory.db, profile_id, [{"title": "T", "artist": "A", "source": "deezer"}]
        )
    out = await build_constraints(_decision(wants_fresh=True), profile_id, memory)
    assert out.ranker.fresh is expected_ranker_fresh
    assert out.proposer.fresh_instruction is True


# -- wiring ----------------------------------------------------------------

async def _chat_in(db, **profile_fields) -> Conversation:
    """A profile and the chat its turns run in."""
    profile = UserProfile(user_id=SESSION, **profile_fields)
    db.add(profile)
    await db.flush()
    conversation = Conversation(profile_id=profile.id)
    db.add(conversation)
    await db.flush()
    return conversation


async def _chat(db, conversation: Conversation, message: str) -> dict:
    return await recommendations.recommend(
        recommendations.RecommendationsRequest(
            conversation_id=conversation.id, message=message
        ),
        profile_id=conversation.profile_id,
        db=db,
    )


async def test_conflicting_plan_returns_ask_followup_envelope(
    db, outbox, catalog, monkeypatch
):
    """The conflict override travels the same envelope and transcript path as a
    planner ask_followup."""
    conversation = await _chat_in(db, profile_text="likes rock")
    conflicted = _decision(more_by_artist="Beatles", exclude_artists=["Beatles"])

    async def fake_plan(*_args, **_kwargs):
        return conflicted

    monkeypatch.setattr(recommendations.planner, "plan", fake_plan)

    result = await _chat(db, conversation, "mais Beatles, sem Beatles")
    await outbox.drain(timeout=0.5)

    question = reply_text.text("conflict_artist", "en").format(artist="Beatles")
    assert result == {
        "items": [], "summary": question, "source_counts": {},
        "conversation_id": conversation.id, "message_id": result["message_id"],
        "profile_rewritten": False,
    }
    recent = await MemoryService(db).get_recent_messages(
        conversation.profile_id, conversation.id
    )
    assert [(m.role, m.content) for m in recent] == [
        ("user", "mais Beatles, sem Beatles"),
        ("assistant", question),
    ]
    assert recent[-1].id == result["message_id"]


def _route_fakes(
    monkeypatch, plans: dict[str, PlanDecision], asked: tuple[str, ...] = ()
) -> dict:
    """Script the planner per message and capture what reaches the generator. A
    scripted yes only confirms when the planner is shown the `asked` terms."""
    captured = {}

    async def fake_plan(
        _profile_id, _conversation_id, message, _db, _record=None,
        recent_recommendations=(), pending_terms=(),
    ):
        plan = plans[message]
        if plan.confirms_pending and pending_terms != asked:
            plan = replace(plan, confirms_pending=False)
        return plan

    async def fake_generate(
        message, limit, profile_id, _db, conversation,
        plan=None, constraints=None, record=None, preferred_catalog=None,
        language=None, request=None,
    ):
        captured.update(
            message=message, request=request, plan=plan, constraints=constraints,
            record=record,
        )
        return {"items": [], "summary": "ok", "source_counts": {}}

    monkeypatch.setattr(recommendations.planner, "plan", fake_plan)
    monkeypatch.setattr(
        recommendations.recommendation_service, "generate_recommendations", fake_generate
    )
    return captured


async def test_constraints_reach_the_generator(db, catalog, monkeypatch):
    """The built ConstraintSet and the plan both arrive at
    generate_recommendations."""
    conversation = await _chat_in(db, profile_text="likes rock")
    decision = _decision(genres_wanted=ScopedValues(values=["jazz"]))
    captured = _route_fakes(monkeypatch, {"quero jazz": decision})

    result = await _chat(db, conversation, "quero jazz")

    assert result["summary"] == "ok"
    assert captured["plan"] is decision
    assert isinstance(captured["constraints"], ConstraintSet)
    assert captured["constraints"].ranker.target_genres == ["jazz"]
    # The route's own record travels down, carrying the planner and
    # constraint-builder timings the generator never sees.
    assert set(captured["record"].timings) == {
        "profile_load", "planner", "constraint_builder"
    }


@pytest.mark.parametrize(
    "avoid,terms,request_flags",
    [
        pytest.param(
            ("pagode",),
            "pagode",
            {
                "exclude_artists": ["Thiaguinho"],
                "genres_wanted": ScopedValues(values=["pagode"], exclusive=True),
            },
            id="genre",
        ),
        pytest.param(("Anitta",), "Anitta", {"more_by_artist": "anitta"}, id="artist"),
        pytest.param(
            ("Anitta",), "Anitta", {"similar_to_artists": ["anitta", "Ludmilla"]},
            id="co-seed",
        ),
        # "metal" overlaps both avoided terms, so one question names both and one yes lifts both.
        pytest.param(
            ("metal", "heavy metal"), "metal e heavy metal",
            {"genres_wanted": ScopedValues(values=["metal"])},
            id="overlapping",
        ),
    ],
)
async def test_a_yes_after_the_avoid_question_lifts_that_term_for_the_turn(
    db, catalog, monkeypatch, avoid, terms, request_flags
):
    """A confirming turn the planner reads as chitchat replays the asking request as
    a recommend, answering its text with only the asked terms lifted, and spends the question."""
    conversation = await _chat_in(
        db, taste_features=json.dumps({"avoid": [*avoid, "sertanejo"]}), language="pt-BR"
    )
    request = _decision(**request_flags)
    outage = PlanDecision(action="chitchat", fallback_reason="provider_error")
    captured = _route_fakes(
        monkeypatch, {"quero": request, "sim?": outage, "sim": CONFIRMS}, asked=avoid
    )

    asked = await _chat(db, conversation, "quero")
    assert asked["summary"] == reply_text.text("conflict_avoid", "pt-BR").format(
        terms=terms
    )

    failed = await _chat(db, conversation, "sim?")
    assert failed["summary"] == reply_text.text("outage_apology", "pt-BR")

    lifted = await _chat(db, conversation, "sim")
    assert lifted["summary"] == "ok"
    assert captured["message"] == "sim"
    assert captured["request"] == "quero"
    assert captured["plan"].action == "recommend"
    assert captured["plan"].flags == request.flags
    assert captured["constraints"].gates.avoid == ["sertanejo"]
    assert captured["record"].planner_action == "recommend"
    assert set(captured["record"].planner_flags) == set(request_flags)
    assert captured["record"].conflict_override == "avoid_confirmed"
    assert pending_conflict.take(conversation.profile_id, conversation.id) is None


async def test_a_yes_in_another_chat_does_not_lift_the_term(
    db, catalog, monkeypatch
):
    """The question was asked in one chat; answering it elsewhere is chitchat and
    leaves the avoid gate standing."""
    asking = await _chat_in(db, taste_features=AVOID_FEATURES)
    elsewhere = Conversation(profile_id=asking.profile_id)
    db.add(elsewhere)
    await db.flush()
    pending_conflict.remember(asking.profile_id, asking.id, PAGODE_CONFLICT)
    captured = _route_fakes(monkeypatch, {"sim": CONFIRMS})

    await _chat(db, elsewhere, "sim")

    assert captured == {}
    assert pending_conflict.take(asking.profile_id, elsewhere.id) is None
    assert pending_conflict.take(asking.profile_id, asking.id) == PAGODE_CONFLICT


async def test_a_no_after_the_avoid_question_keeps_the_gate(db, catalog, monkeypatch):
    """A refusal spends the question and the turn proceeds as planned, with the
    avoid list intact; a later yes has nothing left to confirm."""
    conversation = await _chat_in(db, taste_features=AVOID_FEATURES)
    pending_conflict.remember(conversation.profile_id, conversation.id, PAGODE_CONFLICT)
    confirming = PlanDecision(
        action="ask_followup", followup_question="Which artist?", confirms_pending=True
    )
    captured = _route_fakes(monkeypatch, {
        "não, jazz então": _decision(genres_wanted=ScopedValues(values=["jazz"])),
        "sim": confirming,
    })

    await _chat(db, conversation, "não, jazz então")

    assert captured["constraints"].gates.avoid == ["pagode", "sertanejo"]
    assert captured["record"].conflict_override is None
    assert pending_conflict.take(conversation.profile_id, conversation.id) is None

    captured.clear()
    assert (await _chat(db, conversation, "sim"))["summary"] == "Which artist?"
    assert captured == {}
