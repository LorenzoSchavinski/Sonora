"""Constraint builder invariants (spec §5.10, §6, §6.1) plus the recommend-route
wiring. Catalog and Last.fm/Deezer contracts are faked at the constraints
modules' import sites — no live lookups. Conflict-validator coverage migrated
from test_planner.py, adapted to the canonical-aware builder."""
import asyncio
import logging
from collections import Counter

import pytest

from app.api import recommendations
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key, track_key
from app.llm.prompts import responder_prompt
from app.llm.prompts.proposer_prompt import build_proposer_prompt
from app.models.profile import UserProfile
from app.services import recommendation_service
from app.services.constraints import ConflictOverride, ConstraintSet, build_constraints
from app.services.constraints import builder, hints, seed_resolution
from app.services.constraints.model import RankerContext, ResolvedArtist
from app.services.memory_service import MemoryService
from app.services.planner import PlanDecision, PlanFlags, ScopedValues
from app.services.request_telemetry import RequestRecord

SESSION = "cb-session"


def _decision(**flag_overrides) -> PlanDecision:
    return PlanDecision(flags=PlanFlags(**flag_overrides))


def _artist_row(name, artist_id=1, genres=(), tags=(), country=None) -> dict:
    return {
        "artist_id": artist_id, "mbid": f"mb-{artist_id}", "name": name,
        "genres": list(genres), "tags": list(tags),
        "country_code": country, "comment": None,
    }


def _candidate(artist: str, title: str) -> CandidateTrack:
    """The batch a gate test is bound to — the gates judge a population, not a
    lone credit (see app/catalog/alias_index.py)."""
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
        return fake.similar

    async def related_artists(artist, limit=10):
        return fake.related

    monkeypatch.setattr(seed_resolution, "resolve_artist", resolve_artist)
    monkeypatch.setattr(seed_resolution, "resolve_recording", resolve_recording)
    monkeypatch.setattr(seed_resolution, "artist_top_tags", artist_top_tags)
    monkeypatch.setattr(seed_resolution, "track_top_tags", track_top_tags)
    monkeypatch.setattr(seed_resolution, "artist_bio", artist_bio)
    # Discogs is the other bio/members source and was the one stub missing here:
    # with a DISCOGS_TOKEN in the ambient .env these tests hit the live API.
    monkeypatch.setattr(seed_resolution, "artist_info", artist_info)
    # Last.fm's presence is read from config now (lastfm_lookup.is_enabled), and
    # it gates both the §5.2 song rescue and the phase-2 track-tag fill — an
    # ambient .env must not decide whether the stubs above are consulted.
    monkeypatch.setattr(seed_resolution, "lastfm_enabled", lambda: True)
    monkeypatch.setattr(hints, "artist_tag_neighbors", artist_tag_neighbors)
    monkeypatch.setattr(hints, "artist_relationships", artist_relationships)
    monkeypatch.setattr(hints, "similar_artists", similar_artists)
    monkeypatch.setattr(hints, "related_artists", related_artists)
    return fake


@pytest.fixture
def memory(db) -> MemoryService:
    return MemoryService(db)


# -- §6.1 conflicts --------------------------------------------------------

async def test_canonical_artist_conflict_overrides(catalog, memory):
    """"Beatles" and "The Beatles" resolve to the same MB artist → conflict."""
    catalog.artists["beatles"] = _artist_row("The Beatles", 1)
    catalog.artists["the beatles"] = _artist_row("The Beatles", 1)
    out = await build_constraints(
        _decision(more_by_artist="Beatles", exclude_artists=["The Beatles"]),
        SESSION, memory,
    )
    assert isinstance(out, ConflictOverride)
    assert out.reason == "artist_conflict"
    assert out.followup_question == builder.CONFLICT_ARTIST_EN.format(artist="Beatles")


async def test_normalized_equality_conflict_without_mb(catalog, memory):
    """Migrated from test_planner: punctuation variants collide unresolved."""
    out = await build_constraints(
        _decision(more_by_artist="The Beatles", exclude_artists=["the beatles!"]),
        SESSION, memory,
    )
    assert isinstance(out, ConflictOverride)
    assert out.reason == "artist_conflict"


async def test_cross_script_artist_conflict_overrides(catalog, memory):
    """MB canonicalizes the focus to its native-script name while the exclusion
    stays the planner's romanized string with no MB row to match it on: the
    exact key comparison misses the conflict, the alias comparison does not."""
    catalog.artists["tokyoてふてふ"] = _artist_row("TOKYOてふてふ", 1)
    out = await build_constraints(
        _decision(more_by_artist="TOKYOてふてふ", exclude_artists=["Tokyo Tefutefu"]),
        SESSION, memory,
    )
    assert isinstance(out, ConflictOverride)
    assert out.reason == "artist_conflict"


async def test_fuzzy_genre_conflict_overrides(catalog, memory):
    """metalcore vs metal is stem-Jaccard ≥ 0.5 (§5.5) → conflict."""
    out = await build_constraints(
        _decision(
            genres_wanted=ScopedValues(values=["metalcore"]),
            exclude_genres=["metal"],
        ),
        SESSION, memory,
    )
    assert isinstance(out, ConflictOverride)
    assert out.reason == "genre_conflict"
    assert out.followup_question == builder.CONFLICT_GENRE_EN.format(genre="metalcore")


async def test_below_threshold_genres_do_not_conflict(catalog, memory):
    out = await build_constraints(
        _decision(genres_wanted=ScopedValues(values=["jazz"]), exclude_genres=["rock"]),
        SESSION, memory,
    )
    assert isinstance(out, ConstraintSet)
    assert out.ranker.target_genres == ["jazz"]
    assert out.gates.exclude_genres == ["rock"]
    assert out.ranker.exclude_genres_active is True
    assert out.gates.genre_gate is None  # non-exclusive → no gate


async def test_empty_exclusive_genres_yield_no_gate(catalog, memory):
    """§3.1: exclusive with empty values is invalid — the planner drops it at
    parse time; the builder mirrors the country_gate guard as defense in
    depth, since an empty exclusive gate would block everything."""
    out = await build_constraints(
        _decision(genres_wanted=ScopedValues(values=[], exclusive=True)),
        SESSION, memory,
    )
    assert out.gates.genre_gate is None


async def test_no_conflict_composes_a_constraint_set(catalog, memory):
    """Migrated from test_planner: distinct artists/genres pass through."""
    out = await build_constraints(
        _decision(
            more_by_artist="Tame Impala",
            exclude_artists=["Coldplay"],
            genres_wanted=ScopedValues(values=["rock"]),
            exclude_genres=["rap"],
        ),
        SESSION, memory,
    )
    assert isinstance(out, ConstraintSet)
    assert out.gates.focus_artist is not None
    assert out.gates.focus_artist.name == "Tame Impala"
    assert "coldplay" in out.gates.artist_blocks
    assert out.ranker.target_genres == ["rock"]
    assert out.gates.exclude_genres == ["rap"]


async def test_seed_in_exclude_is_not_a_conflict(catalog, memory):
    """§5.10: exclusion wins — the seed leaves the grounding, no override."""
    catalog.artists["coldplay"] = _artist_row("Coldplay", 2)
    out = await build_constraints(
        _decision(similar_to_artists=["Coldplay"], exclude_artists=["Coldplay"]),
        SESSION, memory,
    )
    assert isinstance(out, ConstraintSet)
    assert out.grounding.seed_artists == []
    assert "coldplay" in out.gates.artist_blocks


async def test_non_recommend_action_is_rejected(catalog, memory):
    with pytest.raises(ValueError):
        await build_constraints(
            PlanDecision(action="chitchat", flags=PlanFlags(more_by_artist="X")),
            SESSION, memory,
        )


# -- §5.10 precedence ------------------------------------------------------

async def test_target_genre_precedence(db, catalog, memory):
    """Explicit targets > song tags > artist genres > profile genres."""
    db.add(
        UserProfile(
            session_id=SESSION,
            taste_features='{"genres": ["profile genre"]}',
        )
    )
    await db.flush()
    catalog.artists["slowdive"] = _artist_row("Slowdive", 4, genres=["shoegaze"], tags=["dream pop"])
    catalog.recordings["karma police"] = _recording_row(
        "Karma Police", "Radiohead", 3, genres=["art rock"], tags=["alternative"]
    )
    seeds = {"similar_to_artists": ["Slowdive"],
             "similar_to_songs": [{"artist": "", "title": "Karma Police"}]}

    full = await build_constraints(
        _decision(**seeds, genres_wanted=ScopedValues(values=["jazz"])), SESSION, memory
    )
    assert full.ranker.target_genres == ["jazz"]

    songs = await build_constraints(_decision(**seeds), SESSION, memory)
    assert songs.ranker.target_genres == ["art rock", "alternative"]

    artists = await build_constraints(
        _decision(similar_to_artists=["Slowdive"]), SESSION, memory
    )
    assert artists.ranker.target_genres == ["shoegaze", "dream pop"]
    for result in (full, songs, artists):
        assert result.ranker.profile_neutral is False
        assert "profile genre" not in result.ranker.target_genres


async def test_multi_seed_union_grounding_and_blocks(catalog, memory):
    catalog.artists["slowdive"] = _artist_row("Slowdive", 4, genres=["shoegaze"])
    catalog.artists["ride"] = _artist_row("Ride", 5, genres=["shoegaze", "britpop"])
    out = await build_constraints(
        _decision(similar_to_artists=["Slowdive", "Ride"]), SESSION, memory
    )
    assert [a.canonical_name for a in out.grounding.seed_artists] == ["Slowdive", "Ride"]
    assert out.ranker.target_genres == ["shoegaze", "britpop"]
    assert {"slowdive", "ride"} <= out.gates.artist_blocks


async def test_builder_phases_and_bio_are_timed_apart(catalog, memory):
    """§15: OWNER-9 grants the bio race its own 5.0 s budget, independent of the
    builder's 1.5 s — one combined number leaves neither revisable."""
    catalog.artists["slowdive"] = _artist_row("Slowdive", 4, genres=["shoegaze"])
    catalog.bios["slowdive"] = "a shoegaze band"
    record = RequestRecord()

    await build_constraints(
        _decision(similar_to_artists=["Slowdive"]), SESSION, memory, record
    )

    assert set(record.substages["constraint_builder"]) == {"phase1", "phase2", "bio"}
    # The bio race runs inside phase 2, so its own timing can only be shorter.
    section = record.substages["constraint_builder"]
    assert section["bio"].total <= section["phase2"].total


async def test_seed_block_registers_both_spellings(catalog, memory):
    """§5.1 seed folding blocks the seed under MB's canonical name AND the
    planner's own string. Registering only the canonical one would leave the
    romanized credit to the alias path, which declines as soon as a second
    native spelling contests the romanization — and the seed would come back as
    its own recommendation."""
    catalog.artists["yorushika"] = _artist_row("ヨルシカ", 3)
    out = await build_constraints(
        _decision(similar_to_artists=["Yorushika"]), SESSION, memory
    )
    assert {
        normalize_dedup_key("Yorushika"), normalize_dedup_key("ヨルシカ")
    } <= out.gates.artist_blocks
    # Exact keys, so the block holds whatever else the batch contains.
    gates = out.gates.for_batch([_candidate("Yorushika", "Say It Ain't So")])
    assert gates.blocks_artist("Yorushika")


async def test_more_by_artist_branch(catalog, memory):
    """Seed resolution skipped entirely; focus set; restriction gates apply;
    novelty fully disabled while wants_fresh survives (§5.3, §5.10)."""
    catalog.artists["tame impala"] = _artist_row("Tame Impala", 6, genres=["psychedelic rock"])
    # Exposure record so the §5.9 guard lets fresh through.
    await memory.save_assistant_message(
        SESSION, "reply", [{"title": "T", "artist": "A", "source": "deezer"}]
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
        SESSION, memory,
    )
    assert isinstance(out, ConstraintSet)
    # similar_to_* resolvers never ran: one resolve_artist call for the focus.
    assert catalog.calls["resolve_recording"] == 0
    assert catalog.calls["resolve_artist"] == 1
    assert out.gates.focus_artist is not None
    assert out.gates.focus_artist.canonical_name == "Tame Impala"
    assert out.grounding.seed_artists == []
    assert out.grounding.seed_songs == []
    assert out.grounding.hints == []
    assert out.gates.artist_blocks == set()  # no seed folding on this branch
    assert out.gates.genre_gate == ["psych rock"]  # restriction gates still bind
    assert out.ranker.novelty is False
    assert out.proposer.novelty_instruction is False
    assert out.ranker.fresh is True
    assert out.proposer.fresh_instruction is True


async def test_seed_song_artist_is_not_blocked(catalog, memory):
    """§5.2/OWNER-2: only seed ARTISTS and exclusions block."""
    catalog.recordings["bohemian rhapsody"] = _recording_row(
        "Bohemian Rhapsody", "Queen", 7, genres=["rock"]
    )
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "Queen", "title": "Bohemian Rhapsody"}]),
        SESSION, memory,
    )
    assert "queen" not in out.gates.artist_blocks


# -- §5.2 seed-song track blocks -------------------------------------------

async def test_resolved_seed_song_blocks_its_canonical_key(catalog, memory):
    catalog.recordings["bohemian rhapsody"] = _recording_row(
        "Bohemian Rhapsody", "Queen", 7, genres=["rock"]
    )
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "", "title": "bohemian rhapsody"}]),
        SESSION, memory,
    )
    assert out.gates.track_blocks == {("queen", "bohemian rhapsody")}


async def test_unresolved_seed_song_blocks_the_raw_pair(catalog, memory):
    """No MB hit, but the planner gave an artist — the key is still formable,
    qualifier-stripped like every other dedup key (§0)."""
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "Duster", "title": "Sub Rosa (Live)"}]),
        SESSION, memory,
    )
    assert out.gates.track_blocks == {("duster", "sub rosa")}


async def test_resolved_seed_song_also_blocks_the_planner_pair(catalog, memory):
    """Same rule as the artist blocks: MB canonicalized both halves into the
    native script, so the pair the listener actually named is registered
    alongside it rather than left to the alias path."""
    catalog.recordings["hatsukoi"] = _recording_row("初恋", "ヨルシカ", 3)
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "Yorushika", "title": "Hatsukoi"}]),
        SESSION, memory,
    )
    assert out.gates.track_blocks == {
        track_key("ヨルシカ", "初恋"), track_key("Yorushika", "Hatsukoi")
    }
    gates = out.gates.for_batch([_candidate("Yorushika", "Hatsukoi")])
    assert gates.blocks_track("Yorushika", "Hatsukoi")


async def test_seed_song_block_catches_the_romanized_credit(catalog, memory):
    """§5.2 the same way §5.4 does: the block key is MB's native-script credit,
    the catalog will offer the track under the romanized one."""
    catalog.recordings["misery"] = _recording_row("Misery", "TOKYOてふてふ", 1)
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "", "title": "Misery"}]),
        SESSION, memory,
    )
    # Cross-script membership is judged against the batch being gated, so the
    # candidates are declared before they are tested (see constraints/model.py).
    gates = out.gates.for_batch(
        [_candidate("Tokyo Tefutefu", "Misery"), _candidate("Yorushika", "Misery")]
    )
    assert gates.blocks_track("Tokyo Tefutefu", "Misery")
    assert not gates.blocks_track("Yorushika", "Misery")


async def test_title_only_unresolved_seed_song_cannot_be_blocked(catalog, memory):
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "", "title": "Unknown Song"}]),
        SESSION, memory,
    )
    assert out.gates.track_blocks == set()
    assert "seed_song_unblockable:Unknown Song" in out.degraded


# -- §11 ranker context ----------------------------------------------------

async def test_ranker_context_carries_profile_and_exposure(db, catalog, memory):
    db.add(
        UserProfile(
            session_id=SESSION,
            taste_features='{"genres": ["Shoegaze"], "artists_core": ["Slowdive"]}',
        )
    )
    await db.flush()
    await memory.save_assistant_message(
        SESSION,
        "reply",
        [{"title": "Alison", "artist": "Slowdive", "source": "deezer",
          "genres": ["Shoegaze"]}],
    )
    out = await build_constraints(
        _decision(genres_wanted=ScopedValues(values=["jazz"])), SESSION, memory
    )
    assert out.ranker_context == RankerContext(
        profile_genres=["shoegaze"],
        core_artist_keys={"slowdive"},
        artist_exposure={"slowdive": 1},
        genre_exposure={"shoegaze": 1},
        genres_wanted_active=True,
    )


async def test_empty_profile_yields_the_neutral_ranker_context(catalog, memory):
    out = await build_constraints(_decision(), SESSION, memory)
    assert out.ranker_context == RankerContext()


# -- phase-2 Last.fm gap-fill (§5.1, §5.2) ---------------------------------

async def test_song_tag_vector_folds_lastfm_track_tags(catalog, memory):
    """§5.2: tag vector = MB recording tags + Last.fm track tags, deduped;
    the folded vector feeds target-genre precedence."""
    catalog.recordings["karma police"] = _recording_row(
        "Karma Police", "Radiohead", 3, genres=["art rock"]
    )
    catalog.track_tags["karma police"] = ["melancholic", "art rock"]
    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "", "title": "Karma Police"}]),
        SESSION, memory,
    )
    assert out.grounding.seed_songs[0].tag_vector == ["art rock", "melancholic"]
    assert out.ranker.target_genres == ["art rock", "melancholic"]


async def test_seed_bio_gap_filled_but_not_for_excludes(catalog, memory):
    catalog.artists["radiohead"] = _artist_row("Radiohead", 3, genres=["art rock"])
    catalog.bios["radiohead"] = "English rock band."
    catalog.bios["coldplay"] = "Must not be fetched."
    out = await build_constraints(
        _decision(similar_to_artists=["Radiohead"], exclude_artists=["Coldplay"]),
        SESSION, memory,
    )
    assert out.grounding.seed_artists[0].bio == "English rock band."
    assert catalog.calls["artist_bio"] == 1  # seeds only, never excludes


async def test_focus_artist_gets_a_bio(catalog, memory):
    catalog.artists["tame impala"] = _artist_row("Tame Impala", 6, genres=["psych rock"])
    catalog.bios["tame impala"] = "Kevin Parker's project."
    out = await build_constraints(_decision(more_by_artist="Tame Impala"), SESSION, memory)
    assert out.gates.focus_artist.bio == "Kevin Parker's project."


# -- degrade ---------------------------------------------------------------

async def test_unresolved_seed_kept_as_bare_name(catalog, memory):
    out = await build_constraints(
        _decision(similar_to_artists=["Obscure Band"]), SESSION, memory
    )
    assert isinstance(out, ConstraintSet)  # never silently empty
    seed = out.grounding.seed_artists[0]
    assert seed.resolved is False
    assert seed.name == "Obscure Band"
    assert "seed_unresolved:Obscure Band" in out.degraded


async def test_unresolved_exclude_gets_a_degraded_note(catalog, memory):
    out = await build_constraints(
        _decision(exclude_artists=["Coldplay"]), SESSION, memory
    )
    assert "exclude_unresolved:Coldplay" in out.degraded


async def test_phase1_timeout_logs_warning_and_degrades(catalog, memory, monkeypatch, caplog):
    async def slow_resolve_artist(name):
        await asyncio.sleep(0.3)
        return None

    patched_budget_s = 0.05
    monkeypatch.setattr(seed_resolution, "resolve_artist", slow_resolve_artist)
    monkeypatch.setattr(builder, "BUILDER_BUDGET_S", patched_budget_s)

    with caplog.at_level(logging.WARNING, logger="app.services.constraints.builder"):
        out = await build_constraints(
            _decision(similar_to_artists=["Obscure Band"]), SESSION, memory
        )
    assert "builder_timeout" in out.degraded
    # The log formats BUILDER_BUDGET_S with %.1f, so the expected string must be
    # derived from the patched value rather than hardcoded — 0.05 happens to
    # round to "0.1s", the same digits the unpatched 1.5s default never produces.
    assert f"{patched_budget_s:.1f}s" in caplog.text
    assert "1/1" in caplog.text


async def test_phase2_keeps_its_floor_when_phase1_burns_the_deadline(
    catalog, memory, monkeypatch
):
    """Phase 2 used to get `deadline - now` outright, so a slow phase-1
    resolution left it exactly zero — and asyncio.wait(timeout=0) cancels the
    whole fan-out before a single request can land. The floor keeps the seed
    that DID resolve grounded."""
    catalog.artists["radiohead"] = _artist_row("Radiohead", 3, genres=["art rock"])

    async def resolve_artist(name):
        if name == "Slow Band":
            await asyncio.sleep(0.3)
        return catalog.artists.get(name.lower())

    async def similar_artists(artist, limit=10):
        await asyncio.sleep(0.02)
        return ["Muse"]

    async def no_discogs(name):
        return None

    monkeypatch.setattr(seed_resolution, "resolve_artist", resolve_artist)
    monkeypatch.setattr(seed_resolution, "artist_info", no_discogs)
    monkeypatch.setattr(hints, "similar_artists", similar_artists)
    monkeypatch.setattr(builder, "BUILDER_BUDGET_S", 0.05)
    monkeypatch.setattr(builder, "PHASE2_FLOOR_S", 0.2)

    out = await build_constraints(
        _decision(similar_to_artists=["Radiohead", "Slow Band"]), SESSION, memory
    )

    assert "builder_timeout" in out.degraded  # phase 1 really did overrun
    assert "hints_timeout" not in out.degraded
    assert "Muse" in [name for hint in out.grounding.hints for name in hint.names]


async def test_budget_expired_seed_artist_reads_as_never_looked_up(
    catalog, memory, monkeypatch
):
    """A seed whose MB task the deadline cancelled was never looked up, so it
    must carry the same `lookup_failed` signal a raising lookup does: downstream
    renders unresolved-without-the-flag as "could not be found in our data",
    which would state a search result we never obtained."""
    async def slow_resolve_artist(name):
        await asyncio.sleep(0.3)
        return _artist_row(name)

    monkeypatch.setattr(seed_resolution, "resolve_artist", slow_resolve_artist)
    monkeypatch.setattr(builder, "BUILDER_BUDGET_S", 0.05)

    out = await build_constraints(
        _decision(similar_to_artists=["Björk"]), SESSION, memory
    )
    seed = out.grounding.seed_artists[0]
    assert seed.resolved is False
    assert seed.lookup_failed is True
    assert "builder_timeout" in out.degraded  # telemetry still tells the two apart
    assert recommendation_service._failed_lookup_count(out) == 1
    # Every seed timed out and none resolved → the request was never grounded.
    assert recommendation_service._resolution_outage(out) is True
    line = responder_prompt._seed_artist_lines(out.grounding.seed_artists)[0]
    assert "could not be looked up" in line
    assert "could not be found" not in line


async def test_budget_expired_seed_song_reads_as_never_looked_up(
    catalog, memory, monkeypatch
):
    async def slow_resolve_recording(title, artist=None):
        await asyncio.sleep(0.3)
        return _recording_row(title, artist or "Someone")

    monkeypatch.setattr(seed_resolution, "resolve_recording", slow_resolve_recording)
    monkeypatch.setattr(builder, "BUILDER_BUDGET_S", 0.05)

    out = await build_constraints(
        _decision(similar_to_songs=[{"artist": "Björk", "title": "Hyperballad"}]),
        SESSION, memory,
    )
    song = out.grounding.seed_songs[0]
    assert song.resolved is False
    assert song.lookup_failed is True
    assert recommendation_service._resolution_outage(out) is True
    line = responder_prompt._seed_song_lines(out.grounding.seed_songs)[0]
    assert "could not be looked up" in line
    assert "could not be found" not in line


async def test_budget_expired_focus_artist_reads_as_a_technical_failure(
    catalog, memory, monkeypatch
):
    async def slow_resolve_artist(name):
        await asyncio.sleep(0.3)
        return _artist_row(name)

    monkeypatch.setattr(seed_resolution, "resolve_artist", slow_resolve_artist)
    monkeypatch.setattr(builder, "BUILDER_BUDGET_S", 0.05)

    out = await build_constraints(_decision(more_by_artist="Björk"), SESSION, memory)
    focus = out.gates.focus_artist
    assert focus.resolved is False
    assert focus.lookup_failed is True
    cause = recommendation_service._focus_cause(focus, {"proposed": 0})
    assert "never checked" in cause
    assert "could not be found" not in cause


async def test_genuinely_unknown_seed_is_not_flagged_as_a_lookup_failure(
    catalog, memory
):
    """The contrast case: MB answered, it simply has no such artist. That one
    does earn the not-found wording."""
    out = await build_constraints(
        _decision(similar_to_artists=["Obscure Band"]), SESSION, memory
    )
    seed = out.grounding.seed_artists[0]
    assert seed.resolved is False
    assert seed.lookup_failed is False
    assert recommendation_service._failed_lookup_count(out) == 0
    assert recommendation_service._resolution_outage(out) is False
    line = responder_prompt._seed_artist_lines(out.grounding.seed_artists)[0]
    assert "could not be found in our data" in line


async def test_raising_resolver_degrades_to_unresolved(catalog, memory, monkeypatch):
    async def broken(name):
        raise RuntimeError("MB pool down")

    monkeypatch.setattr(seed_resolution, "resolve_artist", broken)
    out = await build_constraints(
        _decision(similar_to_artists=["Slowdive"]), SESSION, memory
    )
    assert isinstance(out, ConstraintSet)
    assert out.grounding.seed_artists[0].resolved is False
    assert "mb_unavailable" in out.degraded


async def test_partial_degrade_still_collides_on_canonical_name(catalog, memory):
    """Resolved "Beatles" → "The Beatles" vs unresolved exclude "The Beatles":
    normalized-equality fallback still finds the conflict (§6.1)."""
    catalog.artists["beatles"] = _artist_row("The Beatles", 1)
    out = await build_constraints(
        _decision(more_by_artist="Beatles", exclude_artists=["The Beatles"]),
        SESSION, memory,
    )
    assert isinstance(out, ConflictOverride)


# -- countries (§5.7) ------------------------------------------------------

async def test_country_variants_map_to_iso(catalog, memory):
    out = await build_constraints(
        _decision(countries=ScopedValues(values=["japan", "Japão", "JP"])),
        SESSION, memory,
    )
    assert out.ranker.target_countries == ["JP"]
    assert out.degraded == []


async def test_unmappable_country_is_dropped(catalog, memory):
    # "ZZ" is 2-letter but not an assigned ISO code — passthrough must reject it.
    out = await build_constraints(
        _decision(countries=ScopedValues(values=["Atlantis", "ZZ"], exclusive=True)),
        SESSION, memory,
    )
    assert out.ranker.target_countries == []
    assert "country_dropped:Atlantis" in out.degraded
    assert "country_dropped:ZZ" in out.degraded
    # Every value dropped → the exclusive gate degrades to inactive.
    assert out.gates.country_gate is None
    assert out.ranker.exclusive_countries is False


# -- hints (§5.1, §6.2) ----------------------------------------------------

async def test_hints_filter_blocks_and_carry_trust(db, catalog, memory):
    catalog.artists["radiohead"] = _artist_row("Radiohead", 3, genres=["art rock"])
    catalog.neighbors = [
        {"name": "Coldplay", "artist_id": 9, "overlap": 3},   # excluded → filtered
        {"name": "Radiohead", "artist_id": 3, "overlap": 5},  # seed itself → filtered
        {"name": "Muse", "artist_id": 10, "overlap": 3},
        {"name": "Sigur Rós", "artist_id": 11, "overlap": 2},
    ]
    catalog.similar = ["Muse", "Portishead"]  # Muse dedups into the MB list
    # Track-keyed blocklist entry for Muse must NOT filter artist hints.
    await memory.add_seen_tracks(SESSION, [{"title": "Hysteria", "artist": "Muse"}])

    out = await build_constraints(
        _decision(similar_to_artists=["Radiohead"], exclude_artists=["Coldplay"]),
        SESSION, memory,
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

    first = await hints.gather_hints([seed], "session-a", set(), [])
    second = await hints.gather_hints([seed], "session-a", set(), [])
    other = await hints.gather_hints([seed], "session-b", set(), [])

    assert first[0].names == second[0].names        # deterministic per session
    assert sorted(first[0].names) == sorted(names)  # membership survives
    assert other[0].names != first[0].names         # differs across seeds


# -- proposer directives (§7) ----------------------------------------------

async def test_proposer_directives_restate_exclusions_and_blocklist(catalog, memory):
    await memory.add_seen_tracks(SESSION, [{"title": "Seen Song", "artist": "Seen Artist"}])
    out = await build_constraints(
        _decision(exclude_artists=["Coldplay"], exclude_genres=["rap"]),
        SESSION, memory,
    )
    assert out.proposer.desired_count == 30
    assert ("seen artist", "seen song") in out.proposer.active_blocklist
    assert out.gates.exclude_genres == ["rap"]
    assert "coldplay" in out.gates.artist_blocks


async def test_novelty_avoid_core_artists_carry_display_names(db, catalog, memory):
    """The proposer prompt renders avoid_core_artists verbatim for the LLM, so
    they carry the profile's display names; hard enforcement stays with the
    normalized RankerContext.core_artist_keys."""
    db.add(
        UserProfile(
            session_id=SESSION,
            taste_features='{"genres": ["rock"], "artists_core": ["The Beatles"]}',
        )
    )
    await db.flush()
    out = await build_constraints(_decision(wants_novelty=True), SESSION, memory)
    assert out.proposer.avoid_core_artists == ["The Beatles"]
    assert out.ranker_context.core_artist_keys == {"the beatles"}


# -- §5.1/§11 proposer profile grounding -----------------------------------
# Asserted on the rendered prompt, not on the directives alone: the failure
# these cover is a prompt that grounds the proposal in nothing and gets nothing
# back, which a populated field alone does not rule out.

PROFILE_FEATURES = (
    '{"genres": ["J-Rock", "Symphonic Metal"], "artists_core": ["Ave Mujica"]}'
)


async def _store_profile(db, features: str = PROFILE_FEATURES) -> None:
    db.add(UserProfile(session_id=SESSION, taste_features=features))
    await db.flush()


async def test_bare_request_grounds_the_proposer_in_the_profile(db, catalog, memory):
    """The commonest turn — action=recommend, every flag empty. Nothing but the
    profile can ground it, and §11 scores it on the profile alone."""
    await _store_profile(db)
    decision = _decision()
    out = await build_constraints(decision, SESSION, memory)
    assert out.proposer.profile_genres == ["j-rock", "symphonic metal"]
    assert out.proposer.profile_core_artists == ["Ave Mujica"]

    text = build_proposer_prompt(decision, out)
    assert "ground the proposal in the explicit intent and the listener profile" in text
    assert "use explicit intent only" not in text
    assert 'genres they listen to: "j-rock", "symphonic metal"' in text
    assert 'artists they already listen to: "Ave Mujica"' in text
    assert "a reference point, not a target" in text


async def test_empty_profile_renders_no_profile_section(catalog, memory):
    """§5.10: an empty profile leaves the pipeline unchanged — no section, no
    empty heading, and the original no-grounding line stands."""
    decision = _decision()
    out = await build_constraints(decision, SESSION, memory)
    assert out.ranker.profile_neutral is True
    assert out.proposer.profile_genres == []
    assert out.proposer.profile_core_artists == []

    text = build_proposer_prompt(decision, out)
    assert "Listener profile" not in text
    assert "genres they listen to" not in text
    assert "Retrieval: no seed context is available; use explicit intent only." in text


async def test_unresolved_seed_falls_back_to_profile_grounding(db, catalog, memory):
    """§5.1: all seeds unresolved and nothing else grounding the turn → the
    proposer proceeds profile-grounded instead of with no grounding at all."""
    await _store_profile(db)
    decision = _decision(similar_to_artists=["Obscure Band"])
    out = await build_constraints(decision, SESSION, memory)
    assert out.proposer.profile_grounded_only is True
    assert out.proposer.profile_genres == ["j-rock", "symphonic metal"]

    text = build_proposer_prompt(decision, out)
    assert "The named seed references were not resolved" in text
    assert 'genres they listen to: "j-rock", "symphonic metal"' in text


async def test_novelty_renders_the_profile_as_a_departure_not_a_target(
    db, catalog, memory
):
    """§5.8: novelty means leaving the profile. The same genres reach the
    proposer as the avoid_ lists and never as taste to propose within."""
    await _store_profile(db)
    decision = _decision(wants_novelty=True)
    out = await build_constraints(decision, SESSION, memory)
    assert out.proposer.profile_genres == []
    assert out.proposer.profile_core_artists == []
    assert out.proposer.avoid_profile_genres == ["j-rock", "symphonic metal"]

    text = build_proposer_prompt(decision, out)
    assert 'Novelty avoid_profile_genres: "j-rock", "symphonic metal".' in text
    assert 'Novelty avoid_core_artists: "Ave Mujica".' in text
    assert "leave the listener profile and seek a different musical area" in text
    assert "Listener profile" not in text
    assert "Propose tracks that fit this taste" not in text


async def test_exclusive_genre_gate_keeps_the_profile_subordinate_to_the_gate(
    db, catalog, memory
):
    """§5.6 exclusive (owner, 2026-08-19): "the profile must not dilute the
    gate" governs the RANKER's scoring, not the proposer prompt — the proposer
    needs the taste to propose this listener's kind of jazz. The gate stays
    dominant in words, so drifting to the profile cannot empty the pool."""
    await _store_profile(db)
    decision = _decision(genres_wanted=ScopedValues(values=["jazz"], exclusive=True))
    out = await build_constraints(decision, SESSION, memory)
    assert out.proposer.profile_genres == ["j-rock", "symphonic metal"]
    assert out.proposer.profile_core_artists == ["Ave Mujica"]
    # Unchanged: the gate and the ranker's exclusive mode.
    assert out.gates.genre_gate == ["jazz"]
    assert out.ranker.exclusive_genres is True

    text = build_proposer_prompt(decision, out)
    assert 'Exclusive genre gate: keep proposals within "jazz"' in text
    assert 'genres they listen to: "j-rock", "symphonic metal"' in text
    assert "The exclusive gate below overrides this taste" in text
    assert "Never leave the gate to stay closer to the taste." in text


async def test_non_exclusive_genres_keep_the_profile_as_background(
    db, catalog, memory
):
    """§5.6 non-exclusive / §11: the genre term is 0.7·target + 0.3·profile, so
    the proposer filling that pool sees what the ranker will score."""
    await _store_profile(db)
    decision = _decision(genres_wanted=ScopedValues(values=["jazz"]))
    out = await build_constraints(decision, SESSION, memory)
    assert out.proposer.profile_genres == ["j-rock", "symphonic metal"]

    text = build_proposer_prompt(decision, out)
    assert 'Genre direction: "jazz" (preferred).' in text
    assert 'genres they listen to: "j-rock", "symphonic metal"' in text


async def test_resolved_seed_turn_carries_no_profile_section(db, catalog, memory):
    """A grounded turn is unchanged: §11's targets are the seed's genres, so the
    seed stays the proposer's only taste context."""
    await _store_profile(db)
    catalog.artists["slowdive"] = _artist_row("Slowdive", 4, genres=["shoegaze"])
    decision = _decision(similar_to_artists=["Slowdive"])
    out = await build_constraints(decision, SESSION, memory)
    assert out.ranker.target_genres == ["shoegaze"]
    assert out.proposer.profile_genres == []

    text = build_proposer_prompt(decision, out)
    assert "Resolved artist seeds:" in text
    assert "Listener profile" not in text


# -- §5.9 fresh guard ------------------------------------------------------

async def test_fresh_without_exposure_is_instruction_only(catalog, memory):
    out = await build_constraints(_decision(wants_fresh=True), SESSION, memory)
    assert out.ranker.fresh is False
    assert out.proposer.fresh_instruction is True


async def test_fresh_with_exposure_enables_both(catalog, memory):
    await memory.save_assistant_message(
        SESSION, "reply", [{"title": "T", "artist": "A", "source": "deezer"}]
    )
    out = await build_constraints(_decision(wants_fresh=True), SESSION, memory)
    assert out.ranker.fresh is True
    assert out.proposer.fresh_instruction is True


async def test_fresh_with_genre_only_exposure_enables_both(catalog, memory):
    """§5.9: "ANY exposure records" — a genre-only hit (no artist) must also
    let fresh through, not just artist_exposure."""
    await memory.save_assistant_message(
        SESSION, "reply",
        [{"title": "T", "artist": "", "source": "deezer", "genres": ["shoegaze"]}],
    )
    assert await memory.artist_exposure(SESSION) == {}
    assert await memory.genre_exposure(SESSION) == {"shoegaze": 1}
    out = await build_constraints(_decision(wants_fresh=True), SESSION, memory)
    assert out.ranker.fresh is True
    assert out.proposer.fresh_instruction is True


# -- wiring ----------------------------------------------------------------

async def test_conflicting_plan_returns_ask_followup_envelope(db, catalog, monkeypatch):
    """recommend route + real builder over faked lookups: the §6.1 override
    travels the same envelope/persist path as a planner ask_followup."""
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.flush()
    conflicted = _decision(more_by_artist="Beatles", exclude_artists=["Beatles"])

    async def fake_plan(session_id, message, _db, _record=None):
        return conflicted

    monkeypatch.setattr(recommendations.planner, "plan", fake_plan)
    payload = recommendations.RecommendationsRequest(message="mais Beatles, sem Beatles")

    result = await recommendations.recommend(payload, session_id=SESSION, db=db)

    question = builder.CONFLICT_ARTIST_EN.format(artist="Beatles")
    assert result == {"items": [], "summary": question, "source_counts": {}}
    recent = await MemoryService(db).get_recent_messages(SESSION)
    assert [(m.role, m.content) for m in recent] == [("assistant", question)]


async def test_constraints_reach_the_generator(db, catalog, monkeypatch):
    """Normal recommend path: the built ConstraintSet (and the plan) arrive at
    generate_recommendations through the accepted-unconsumed seam."""
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.flush()
    decision = _decision(genres_wanted=ScopedValues(values=["jazz"]))
    captured = {}

    async def fake_plan(session_id, message, _db, _record=None):
        return decision

    async def fake_generate(
        profile, message, limit, session_id, _db,
        plan=None, constraints=None, record=None,
    ):
        captured["plan"] = plan
        captured["constraints"] = constraints
        captured["record"] = record
        return {"items": [], "summary": "ok", "source_counts": {}}

    monkeypatch.setattr(recommendations.planner, "plan", fake_plan)
    monkeypatch.setattr(
        recommendations.recommendation_service, "generate_recommendations", fake_generate
    )
    payload = recommendations.RecommendationsRequest(message="quero jazz")

    result = await recommendations.recommend(payload, session_id=SESSION, db=db)

    assert result["summary"] == "ok"
    assert captured["plan"] is decision
    assert isinstance(captured["constraints"], ConstraintSet)
    assert captured["constraints"].ranker.target_genres == ["jazz"]
    # §15: the route's own record travels down, carrying the planner and
    # constraint-builder timings the generator never sees.
    assert set(captured["record"].timings) == {"planner", "constraint_builder"}
