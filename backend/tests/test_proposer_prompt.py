"""Proposer prompt background rendering (§5.1/§5.3): Discogs/Last.fm bio and
members are hedged as unverified and never asserted as fact; absent when
neither source filled them.
"""
from app.llm.prompts.proposer_prompt import _artist_context, build_proposer_prompt
from app.services.constraints.model import (
    ConstraintSet,
    Gates,
    GroundingContext,
    ProposerDirectives,
    RankerContext,
    RankerDirectives,
    ResolvedArtist,
)
from app.services.planner import PlanDecision, PlanFlags


def _constraints(**grounding_overrides) -> ConstraintSet:
    grounding = dict(seed_artists=[], seed_songs=[], hints=[])
    grounding.update(grounding_overrides)
    return ConstraintSet(
        grounding=GroundingContext(**grounding),
        gates=Gates(
            artist_blocks=set(),
            track_blocks=set(),
            focus_artist=None,
            exclude_genres=[],
            genre_gate=None,
            country_gate=None,
        ),
        ranker=RankerDirectives(
            target_genres=[], target_countries=[], novelty=False, fresh=False,
            exclusive_genres=False, exclusive_countries=False,
            exclude_genres_active=False, profile_neutral=True,
        ),
        ranker_context=RankerContext(),
        proposer=ProposerDirectives(
            active_blocklist=set(), profile_grounded_only=False,
            novelty_instruction=False, fresh_instruction=False,
        ),
    )


def _decision(**flag_overrides) -> PlanDecision:
    return PlanDecision(flags=PlanFlags(**flag_overrides))


def test_seed_artist_background_is_hedged_with_members():
    artist = ResolvedArtist(
        query="Radiohead", resolved=True, canonical_name="Radiohead",
        members=["Thom Yorke", "Jonny Greenwood"],
    )
    text = build_proposer_prompt(
        _decision(similar_to_artists=["Radiohead"]),
        _constraints(seed_artists=[artist]),
    )
    assert "background (unverified): members" in text
    assert "Thom Yorke" in text and "Jonny Greenwood" in text


def test_seed_artist_background_is_hedged_with_bio_when_no_members():
    artist = ResolvedArtist(
        query="Radiohead", resolved=True, canonical_name="Radiohead",
        bio="An English rock band.",
    )
    text = build_proposer_prompt(
        _decision(similar_to_artists=["Radiohead"]),
        _constraints(seed_artists=[artist]),
    )
    assert "background (unverified): \"An English rock band.\"" in text


def test_members_and_bio_both_render_when_both_present():
    # §5.1/§5.3 gap-fill fix: Discogs members no longer null out a Last.fm
    # bio, so both can coexist — both render as separate context lines.
    artist = ResolvedArtist(
        query="Radiohead", resolved=True, canonical_name="Radiohead",
        bio="An English rock band.", members=["Thom Yorke"],
    )
    text = build_proposer_prompt(
        _decision(similar_to_artists=["Radiohead"]),
        _constraints(seed_artists=[artist]),
    )
    assert "background (unverified): members" in text
    assert "An English rock band." in text


def test_no_background_line_when_absent():
    # Checks the artist's own context line, not the whole prompt — the
    # HARD RESTRICTIONS rule permanently explains the "background
    # (unverified)" marker regardless of whether any artist carries one.
    artist = ResolvedArtist(query="Radiohead", resolved=True, canonical_name="Radiohead")
    assert "background (unverified)" not in _artist_context(artist)


def test_hard_restriction_hedges_background_as_never_verified():
    text = build_proposer_prompt(_decision(), _constraints())
    assert "background (unverified)" in text
    assert "never a verified fact" in text
    assert "never let it appear in the output tracks" in text
