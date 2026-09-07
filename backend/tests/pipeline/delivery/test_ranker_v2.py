"""Intent-sensitive ranker: every closed-form term, every mode modifier,
penalties, clamp, tie-break and diversity, against hand-computed scores."""
import pytest

from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key
from app.services.constraints.model import RankerContext, RankerDirectives, ResolvedArtist
from app.services.ranker_v2 import rank

CURRENT_YEAR = 2026


def _candidate(
    artist: str = "Slowdive",
    title: str = "Alison",
    *,
    genres=(),
    tags=(),
    country: str | None = None,
    release_year: int | None = None,
    roles=(),
) -> CandidateTrack:
    return CandidateTrack(
        source="deezer",
        source_id=f"{artist}-{title}",
        title=title,
        artist=artist,
        genres=list(genres),
        tags=list(tags),
        country=country,
        release_year=release_year,
        roles=list(roles),
    )


def _directives(
    *,
    target_genres=(),
    target_countries=(),
    novelty=False,
    fresh=False,
    exclusive_genres=False,
    exclusive_countries=False,
    exclude_genres_active=False,
) -> RankerDirectives:
    return RankerDirectives(
        target_genres=list(target_genres),
        target_countries=list(target_countries),
        novelty=novelty,
        fresh=fresh,
        exclusive_genres=exclusive_genres,
        exclusive_countries=exclusive_countries,
        exclude_genres_active=exclude_genres_active,
    )


def _score_of(
    candidate: CandidateTrack,
    directives: RankerDirectives | None = None,
    context: RankerContext | None = None,
) -> float:
    ranked = rank(
        [candidate],
        directives or _directives(),
        context or RankerContext(),
        None,
        CURRENT_YEAR,
    )
    return ranked[0].rank_score


# -- genre term ------------------------------------------------------------

def test_genre_term_neutral_unknown_and_flagged_under_intent():
    """Unknown genre is neutral (0.5) when no genre intent is active, zeroed
    and flagged unverified when it is; a known genre without targets or
    profile falls back to recency alone."""
    known = _candidate(genres=["indie"])
    assert _score_of(known) == pytest.approx(0.05)  # 0.10 · unknown-year 0.5
    assert known.score_band == "low"

    neutral = _candidate()
    assert _score_of(neutral) == pytest.approx(0.325)  # 0.55·0.5 + 0.05
    assert neutral.score_band == "mid"
    assert neutral.roles == []

    flagged = _candidate()
    score = _score_of(
        flagged, _directives(target_genres=["jazz"]), RankerContext(genres_wanted_active=True)
    )
    assert score == pytest.approx(0.05)
    assert flagged.roles == ["unverified_genre"]


def test_pairwise_max_ignores_vector_dilution():
    """A ten-genre vector containing the exact target still scores 1.0, where a
    flattened reading would dilute it toward 1/n."""
    candidate = _candidate(genres=["jazz", *(f"genre {i}" for i in range(9))])
    score = _score_of(
        candidate,
        _directives(target_genres=["jazz"], exclusive_genres=True),
        RankerContext(genres_wanted_active=True),
    )
    assert score == pytest.approx(0.60)  # 0.55·1.0 + 0.05
    assert candidate.score_band == "high"


def test_genre_term_blends_and_falls_back_to_profile():
    with_profile = _score_of(
        _candidate(genres=["jazz"]),
        _directives(target_genres=["jazz"]),
        RankerContext(profile_genres=["jazz"], genres_wanted_active=True),
    )
    without_profile = _score_of(
        _candidate(genres=["jazz"]),
        _directives(target_genres=["jazz"]),
        RankerContext(genres_wanted_active=True),
    )
    assert with_profile == pytest.approx(0.60)       # 0.55·(0.7 + 0.3) + 0.05
    assert without_profile == pytest.approx(0.435)   # 0.55·0.7 + 0.05

    empty_targets = _score_of(
        _candidate(genres=["shoegaze"]), _directives(), RankerContext(profile_genres=["shoegaze"])
    )
    assert empty_targets == pytest.approx(0.60)  # empty target set falls back to profile overlap

    # Seed-derived target_genres are not genre intent, so a profile in context
    # does not blend in.
    seeded = _score_of(
        _candidate(genres=["art rock"]),
        _directives(target_genres=["art rock"]),
        RankerContext(profile_genres=["jazz"]),
    )
    assert seeded == pytest.approx(0.60)


@pytest.mark.parametrize(
    "genres_wanted_active,exclusive_genres,expected_score",
    [
        pytest.param(
            False, False, -0.50,
            id="novelty_without_genre_intent_inverts_the_profile_overlap",
        ),
        pytest.param(
            True, False, 0.27,  # 0.55·(0.7 − 0.3) + 0.05
            id="novelty_with_genres_wanted_negates_the_profile_component",
        ),
        pytest.param(
            True, True, 0.60, id="novelty_with_exclusive_genres_scores_the_pure_target",
        ),
    ],
)
def test_genre_term_under_novelty(genres_wanted_active, exclusive_genres, expected_score):
    score = _score_of(
        _candidate(genres=["jazz"] if genres_wanted_active else ["shoegaze"]),
        _directives(
            novelty=True,
            target_genres=["jazz"] if genres_wanted_active else [],
            exclusive_genres=exclusive_genres,
        ),
        RankerContext(
            profile_genres=["jazz"] if genres_wanted_active else ["shoegaze"],
            genres_wanted_active=genres_wanted_active,
        ),
    )
    assert score == pytest.approx(expected_score)


# -- recency / locale / core / exposure ------------------------------------

def test_recency_ramps_from_five_to_thirty_years():
    def score(year):
        return _score_of(_candidate(genres=["indie"], release_year=year))

    assert score(CURRENT_YEAR) == pytest.approx(0.10)
    assert score(CURRENT_YEAR - 5) == pytest.approx(0.10)
    assert score(CURRENT_YEAR - 10) == pytest.approx(0.08)  # (30−10)/25 = 0.8
    assert score(CURRENT_YEAR - 30) == pytest.approx(0.0)
    assert score(CURRENT_YEAR - 46) == pytest.approx(0.0)
    assert score(None) == pytest.approx(0.05)


def test_locale_scores_only_requested_countries():
    requested = _directives(target_countries=["BR"])
    assert _score_of(_candidate(genres=["mpb"], country="br"), requested) == pytest.approx(0.15)
    assert _score_of(_candidate(genres=["mpb"], country="US"), requested) == pytest.approx(0.05)
    assert _score_of(_candidate(genres=["mpb"]), requested) == pytest.approx(0.05)
    # Flag inactive: no hidden affinity term.
    assert _score_of(_candidate(genres=["mpb"], country="BR")) == pytest.approx(0.05)


def test_core_artist_bonus_flips_under_novelty():
    context = RankerContext(core_artist_keys={"slowdive"})
    assert _score_of(_candidate(genres=["indie"]), _directives(), context) == pytest.approx(0.15)
    assert _score_of(
        _candidate(genres=["indie"]), _directives(novelty=True), context
    ) == pytest.approx(-0.05)


def test_core_and_exposure_read_the_other_script_of_the_same_artist():
    """The profile and exposure history hold MB's native-script key while the
    catalog credits the romanized name, and both terms must still find it."""
    score = _score_of(
        _candidate(artist="Tokyo Tefutefu", genres=["indie"]),
        _directives(),
        RankerContext(
            core_artist_keys={normalize_dedup_key("TOKYOてふてふ")},
            artist_exposure={normalize_dedup_key("TOKYOてふてふ"): 5},
        ),
    )
    # 0.10·0.5 recency + 0.10 core − 0.15·0.5 exposure
    assert score == pytest.approx(0.075)


def test_exposure_takes_the_worse_axis_and_clamps():
    def score(context):
        return _score_of(_candidate(genres=["indie"]), _directives(), context)

    assert score(RankerContext(artist_exposure={"slowdive": 5})) == pytest.approx(-0.025)
    assert score(RankerContext(genre_exposure={"indie": 25})) == pytest.approx(-0.10)
    # 20 recommendations of the artist saturate the term instead of overflowing.
    assert score(RankerContext(artist_exposure={"slowdive": 20})) == pytest.approx(-0.10)


def test_sentiment_scales_with_net_feedback_and_saturates_at_three():
    def score(net):
        return _score_of(
            _candidate(genres=["indie"]),
            _directives(),
            RankerContext(artist_sentiments={"slowdive": net}),
        )

    assert score(3) == pytest.approx(0.20)    # 0.05 recency + 0.15·(3/3)
    assert score(-3) == pytest.approx(-0.10)  # 0.05 − 0.15·(3/3)
    assert score(1) == pytest.approx(0.10)    # 0.05 + 0.15·(1/3)


def test_novelty_drops_liked_artists_but_keeps_disliked_ones_down():
    """Under novelty a liked artist gets no lift — that is what the request
    departs from — while a dislike still pushes the artist away."""
    def score(net):
        return _score_of(
            _candidate(genres=["indie"]),
            _directives(novelty=True),
            RankerContext(artist_sentiments={"slowdive": net}),
        )

    assert score(3) == pytest.approx(0.05)    # 0.05 recency, sentiment zeroed
    assert score(-3) == pytest.approx(-0.10)  # 0.05 − 0.15


def test_sentiment_reads_the_other_script_of_the_same_artist():
    """Feedback was recorded against the native-script credit; the romanized
    spelling of the same artist must read the same verdict."""
    score = _score_of(
        _candidate(artist="Tokyo Tefutefu", genres=["indie"]),
        _directives(),
        RankerContext(artist_sentiments={normalize_dedup_key("TOKYOてふてふ"): 3}),
    )
    # 0.10·0.5 recency + 0.15·(3/3) sentiment
    assert score == pytest.approx(0.20)


def test_fresh_doubles_exposure_and_rewards_untouched_profile_genres():
    """Also covers that the bonus probes the candidate-side genre string
    (genre_exposure is keyed by candidate genres, e.g. 'indie rock' fuzzy-
    matching profile 'rock'), not the profile-side spelling."""
    def score(genre_exposure, candidate_genres=("art rock",), profile_genres=("art rock",)):
        return _score_of(
            _candidate(genres=list(candidate_genres)),
            _directives(fresh=True),
            RankerContext(
                profile_genres=list(profile_genres),
                artist_exposure={"slowdive": 5},
                genre_exposure=genre_exposure,
            ),
        )

    assert score({}) == pytest.approx(0.55)               # 0.55 + 0.05 − 0.15 + 0.10
    assert score({"art rock": 10}) == pytest.approx(0.45)  # best match exposed, no bonus

    def fuzzy_score(genre_exposure):
        return _score_of(
            _candidate(genres=["indie rock"]),
            _directives(fresh=True),
            RankerContext(profile_genres=["rock"], genre_exposure=genre_exposure),
        )

    assert fuzzy_score({"indie rock": 5}) == pytest.approx(0.265)  # 0.325 − 0.30·(5/25), no bonus
    assert fuzzy_score({}) == pytest.approx(0.425)                 # 0.325 + 0.10 bonus
    # The profile-side spelling alone must not read as exposure.
    assert fuzzy_score({"rock": 5}) == pytest.approx(0.425)


# -- penalties, clamp, bands -----------------------------------------------

def test_exclusive_unknown_metadata_is_penalized_once_per_gate():
    candidate = _candidate(roles=["unverified_country"])
    score = _score_of(
        candidate,
        _directives(
            target_genres=["jazz"],
            target_countries=["BR"],
            exclusive_genres=True,
            exclusive_countries=True,
        ),
        RankerContext(genres_wanted_active=True),
    )
    assert score == pytest.approx(-0.55)  # 0.05 − 0.30 − 0.30
    assert candidate.roles == ["unverified_country", "unverified_genre"]


def test_unknown_genre_is_nudged_while_exclusions_are_active():
    score = _score_of(_candidate(), _directives(exclude_genres_active=True))
    assert score == pytest.approx(0.275)  # 0.325 − 0.05


def test_all_terms_combine_into_one_score():
    candidate = _candidate(
        artist="Radiohead", genres=["art rock"], country="BR", release_year=2023
    )
    score = _score_of(
        candidate,
        _directives(target_countries=["BR"]),
        RankerContext(
            profile_genres=["rock"],
            core_artist_keys={"radiohead"},
            artist_exposure={"radiohead": 5},
            artist_sentiments={"radiohead": 2},
        ),
    )
    # 0.55·0.5 + 0.10·1.0 + 0.10·1.0 + 0.10·1.0 − 0.15·0.5 + 0.15·(2/3)
    assert score == pytest.approx(0.60)
    assert candidate.score_band == "high"


# -- tie-break and diversity -----------------------------------------------

def _diversity_batch() -> list[CandidateTrack]:
    return [
        _candidate(title="One", release_year=CURRENT_YEAR),
        _candidate(title="Two", release_year=CURRENT_YEAR - 10),
        _candidate(title="Three"),
        _candidate(artist="Ride", title="Vapour Trail", release_year=1900),
    ]


@pytest.mark.parametrize(
    "focus,expected_order",
    [
        pytest.param(None, ["One", "Two", "Vapour Trail", "Three"], id="overflow_moves_to_tail"),
        pytest.param(
            ResolvedArtist(query="Slowdive", resolved=True, canonical_name="Slowdive"),
            ["One", "Two", "Three", "Vapour Trail"],
            id="focus_artist_exempt_from_cap",
        ),
    ],
)
def test_diversity_cap(focus, expected_order):
    ranked = rank(_diversity_batch(), _directives(), RankerContext(), focus, CURRENT_YEAR)
    assert [c.title for c in ranked] == expected_order


def _cross_script_batch(third_artist: str) -> list[CandidateTrack]:
    """Three tracks by one artist plus a lower-scoring track by another, so the
    cap's tail move is visible in the output order."""
    return [
        _candidate(artist="Tokyo Tefutefu", title="One", release_year=CURRENT_YEAR),
        _candidate(artist="Tokyo Tefutefu", title="Two", release_year=CURRENT_YEAR - 10),
        _candidate(artist=third_artist, title="Three"),
        _candidate(artist="Ride", title="Vapour Trail", release_year=1900),
    ]


def test_focus_exemption_holds_when_the_catalog_credits_the_other_script():
    """MB resolved the focus to its native-script name, so on exact keys alone
    the cap would exile the focus artist's own third track."""
    focus = ResolvedArtist(
        query="Tokyo Tefutefu", resolved=True, canonical_name="TOKYOてふてふ"
    )
    ranked = rank(
        _cross_script_batch("Tokyo Tefutefu"),
        _directives(),
        RankerContext(),
        focus,
        CURRENT_YEAR,
    )
    assert [c.title for c in ranked] == ["One", "Two", "Three", "Vapour Trail"]


