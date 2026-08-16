"""§7 proposer: response envelope parsing, blocklist filtering, retry policy.

The response schema wraps the track array in a top-level object ({"tracks":
[...]}) rather than a bare top-level array, because some OpenAI-compatible
providers (Groq) reject a top-level array under strict json_schema mode;
Gemini accepts both. _parse_tracks must handle the object envelope.
"""
from app.services.constraints.model import (
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
)
from app.services.proposer import ProposedTrack, _clean_tracks, _parse_tracks


def _constraints(desired_count: int = 30, blocklist: set | None = None) -> ConstraintSet:
    return ConstraintSet(
        grounding=GroundingContext(seed_artists=[], seed_songs=[], hints=[]),
        gates=Gates(
            artist_blocks=set(),
            track_blocks=set(),
            focus_artist=None,
            exclude_genres=[],
            genre_gate=None,
            country_gate=None,
        ),
        ranker=RankerDirectives(
            target_genres=[],
            target_countries=[],
            novelty=False,
            fresh=False,
            exclusive_genres=False,
            exclusive_countries=False,
            exclude_genres_active=False,
            profile_neutral=True,
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=blocklist or set(),
            profile_grounded_only=False,
            novelty_instruction=False,
            fresh_instruction=False,
            desired_count=desired_count,
        ),
    )


def test_parse_tracks_unwraps_the_object_envelope():
    content = '{"tracks":[{"artist":"Miles Davis","title":"So What"}]}'
    assert _parse_tracks(content) == [{"artist": "Miles Davis", "title": "So What"}]


def test_parse_tracks_tolerates_a_bare_array():
    content = '[{"artist":"Miles Davis","title":"So What"}]'
    assert _parse_tracks(content) == [{"artist": "Miles Davis", "title": "So What"}]


def test_parse_tracks_strips_markdown_fences():
    content = '```json\n{"tracks":[{"artist":"A","title":"B"}]}\n```'
    assert _parse_tracks(content) == [{"artist": "A", "title": "B"}]


def test_parse_tracks_rejects_missing_tracks_key():
    assert _parse_tracks('{"other":[]}') is None


def test_parse_tracks_rejects_invalid_json():
    assert _parse_tracks("not json") is None


def test_parse_tracks_rejects_non_string_content():
    assert _parse_tracks(None) is None


def test_clean_tracks_drops_blocklisted_and_malformed_entries():
    constraints = _constraints(blocklist={("artist a", "song a")})
    raw = [
        {"artist": "Artist A", "title": "Song A"},  # blocklisted
        {"artist": "Artist B", "title": "Song B"},
        {"artist": "", "title": "Song C"},  # empty artist
        {"artist": "Artist D"},  # missing title
        "not a dict",
        {"artist": "Artist E", "title": "Song E"},
    ]
    cleaned = _clean_tracks(raw, constraints)
    assert cleaned == [
        ProposedTrack(artist="Artist B", title="Song B"),
        ProposedTrack(artist="Artist E", title="Song E"),
    ]


def test_clean_tracks_caps_at_desired_count():
    constraints = _constraints(desired_count=2)
    raw = [{"artist": f"Artist {i}", "title": f"Song {i}"} for i in range(5)]
    assert len(_clean_tracks(raw, constraints)) == 2


def test_clean_tracks_zero_desired_count_yields_nothing():
    constraints = _constraints(desired_count=0)
    raw = [{"artist": "A", "title": "B"}]
    assert _clean_tracks(raw, constraints) == []
