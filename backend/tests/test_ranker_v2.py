"""Intent-sensitive ranker (spec §11): every closed-form term, every mode
modifier from §5.6/§5.8/§5.9, penalties, clamp, tie-break and diversity, with
hand-computed expected scores. Pure functions — no catalog, no DB."""
import pytest

from app.catalog.alias_index import ArtistAliasIndex
from app.catalog.search.candidate import CandidateTrack
from app.catalog.text_normalize import normalize_dedup_key
from app.services import ranker_v2
from app.services.constraints import model
from app.services.constraints.model import RankerContext, RankerDirectives, ResolvedArtist
from app.services.ranker_v2 import rank

CURRENT_YEAR = 2026


def _candidate(
    artist: str = "Slowdive",
    title: str = "Alison",
    *,
    genres=(),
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
        profile_neutral=False,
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


# -- genre term (§11, §5.6, §5.8) ------------------------------------------

def test_known_genre_without_targets_or_profile_scores_recency_only():
    candidate = _candidate(genres=["indie"])
    assert _score_of(candidate) == pytest.approx(0.05)  # 0.10 · unknown-year 0.5
    assert candidate.score_band == "low"


def test_unknown_genre_is_neutral_without_genre_intent():
    candidate = _candidate()
    assert _score_of(candidate) == pytest.approx(0.325)  # 0.55·0.5 + 0.05
    assert candidate.roles == []
    assert candidate.score_band == "mid"


def test_unknown_genre_is_zeroed_and_flagged_under_genre_intent():
    candidate = _candidate()
    score = _score_of(
        candidate,
        _directives(target_genres=["jazz"]),
        RankerContext(genres_wanted_active=True),
    )
    assert score == pytest.approx(0.05)
    assert candidate.roles == ["unverified_genre"]


def test_gate_assigned_unverified_genre_is_not_duplicated():
    candidate = _candidate(roles=["unverified_genre"])
    _score_of(
        candidate,
        _directives(target_genres=["jazz"], exclusive_genres=True),
        RankerContext(genres_wanted_active=True),
    )
    assert candidate.roles == ["unverified_genre"]


def test_pairwise_max_ignores_vector_dilution():
    """A ten-genre vector containing the exact target still scores 1.0 — the
    flattened reading would dilute it toward 1/n."""
    candidate = _candidate(genres=["jazz", *(f"genre {i}" for i in range(9))])
    score = _score_of(
        candidate,
        _directives(target_genres=["jazz"], exclusive_genres=True),
        RankerContext(genres_wanted_active=True),
    )
    assert score == pytest.approx(0.60)  # 0.55·1.0 + 0.05
    assert candidate.score_band == "high"


def test_non_exclusive_genres_wanted_blends_target_and_profile():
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


def test_empty_targets_fall_back_to_profile_overlap():
    score = _score_of(
        _candidate(genres=["shoegaze"]),
        _directives(),
        RankerContext(profile_genres=["shoegaze"]),
    )
    assert score == pytest.approx(0.60)


def test_seed_targets_score_without_the_profile_blend():
    """target_genres from seed tags are not genre intent: plain target score."""
    score = _score_of(
        _candidate(genres=["art rock"]),
        _directives(target_genres=["art rock"]),
        RankerContext(profile_genres=["jazz"]),
    )
    assert score == pytest.approx(0.60)


def test_novelty_without_genre_intent_inverts_the_profile_overlap():
    context = RankerContext(profile_genres=["shoegaze"])
    candidate = _candidate(genres=["shoegaze"])
    assert _score_of(candidate, _directives(novelty=True), context) == pytest.approx(-0.50)
    # §11 is literal here: without genre intent the term IS the inverted
    # profile overlap, so seed-derived targets do not re-enter it.
    seeded = _score_of(
        _candidate(genres=["shoegaze"]),
        _directives(novelty=True, target_genres=["shoegaze"]),
        context,
    )
    assert seeded == pytest.approx(-0.50)


def test_novelty_with_genres_wanted_negates_the_profile_component():
    score = _score_of(
        _candidate(genres=["jazz"]),
        _directives(novelty=True, target_genres=["jazz"]),
        RankerContext(profile_genres=["jazz"], genres_wanted_active=True),
    )
    assert score == pytest.approx(0.27)  # 0.55·(0.7 − 0.3) + 0.05


def test_novelty_with_exclusive_genres_scores_the_pure_target():
    score = _score_of(
        _candidate(genres=["jazz"]),
        _directives(novelty=True, target_genres=["jazz"], exclusive_genres=True),
        RankerContext(profile_genres=["jazz"], genres_wanted_active=True),
    )
    assert score == pytest.approx(0.60)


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
    """The profile and the exposure history hold MB's native-script key; the
    catalog credits the romanized name. Both §11 terms must still find it."""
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


def test_fresh_doubles_exposure_and_rewards_untouched_profile_genres():
    def score(genre_exposure):
        return _score_of(
            _candidate(genres=["art rock"]),
            _directives(fresh=True),
            RankerContext(
                profile_genres=["art rock"],
                artist_exposure={"slowdive": 5},
                genre_exposure=genre_exposure,
            ),
        )

    assert score({}) == pytest.approx(0.55)               # 0.55 + 0.05 − 0.15 + 0.10
    assert score({"art rock": 10}) == pytest.approx(0.45)  # best match exposed, no bonus


# -- penalties, clamp, bands (§5.6, §5.7, §11) -----------------------------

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


def test_score_bands_use_the_spec_thresholds():
    mid = _candidate(genres=["indie"], country="BR")
    _score_of(
        mid,
        _directives(target_countries=["BR"]),
        RankerContext(core_artist_keys={"slowdive"}),
    )
    assert mid.rank_score == pytest.approx(0.25)
    assert mid.score_band == "mid"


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
        ),
    )
    # 0.55·0.5 + 0.10·1.0 + 0.10·1.0 + 0.10·1.0 − 0.15·0.5
    assert score == pytest.approx(0.50)
    assert candidate.score_band == "high"


def test_band_threshold_collapses_float_noise_only():
    """§11 owner clarification: banding reads the round(score, 12) value, so a
    mathematically-exact 0.5 that floats to 0.4999999999999999 still bands
    "high" — but a score genuinely short of the threshold (by more than the
    1e-9 collapse the rounding buys) must not be rescued into "high"."""
    noisy = _candidate(
        artist="Radiohead", genres=["art rock"], country="BR", release_year=2023
    )
    noisy_score = _score_of(
        noisy,
        _directives(target_countries=["BR"]),
        RankerContext(
            profile_genres=["rock"],
            core_artist_keys={"radiohead"},
            artist_exposure={"radiohead": 5},
        ),
    )
    # Raw float sum is 0.49999999999999994, not the mathematically exact 0.5 —
    # round(score, 12) collapses that representation noise before banding.
    assert noisy_score == pytest.approx(0.5)
    assert noisy.score_band == "high"

    genuinely_below = _candidate(
        artist="Radiohead", genres=["art rock"], country="BR", release_year=2023
    )
    below_score = _score_of(
        genuinely_below,
        _directives(target_countries=["BR"]),
        RankerContext(
            profile_genres=["rock"],
            core_artist_keys={"radiohead"},
            # One extra exposure record widens the exposure term from 0.5 to
            # 0.6, a real 0.015 shortfall — far past the 1e-9 collapse band.
            artist_exposure={"radiohead": 6},
        ),
    )
    assert below_score == pytest.approx(0.485)
    assert genuinely_below.score_band == "mid"


def test_floor_clamped_scores_tie_break_on_exposure():
    heavy = _candidate(artist="A", genres=["shoegaze"], release_year=1900,
                       roles=["unverified_country"])
    lighter = _candidate(artist="B", genres=["shoegaze"], release_year=1900,
                         roles=["unverified_country"])
    ranked = rank(
        [heavy, lighter],
        _directives(novelty=True, target_countries=["BR"], exclusive_countries=True),
        RankerContext(
            profile_genres=["shoegaze"],
            core_artist_keys={"a", "b"},
            artist_exposure={"a": 10, "b": 5},
        ),
        None,
        CURRENT_YEAR,
    )
    # Raw −1.10 and −1.025 both clamp to −1.0, so the exposure key decides —
    # and it beats the dedup key, which would have ordered "a" first.
    assert [c.rank_score for c in ranked] == [-1.0, -1.0]
    assert [c.artist for c in ranked] == ["B", "A"]


# -- tie-break and diversity (§11) -----------------------------------------

def test_strict_resolved_outranks_the_topup_lane():
    topup = _candidate(artist="Aaa Band", genres=["indie"], roles=["topup_lane"])
    strict = _candidate(artist="Zzz Band", genres=["indie"])
    ranked = rank([topup, strict], _directives(), RankerContext(), None, CURRENT_YEAR)
    assert [c.artist for c in ranked] == ["Zzz Band", "Aaa Band"]


def test_dedup_key_breaks_the_remaining_ties():
    second = _candidate(artist="B Artist", genres=["indie"])
    first = _candidate(artist="A Artist", genres=["indie"])
    ranked = rank([second, first], _directives(), RankerContext(), None, CURRENT_YEAR)
    assert [c.artist for c in ranked] == ["A Artist", "B Artist"]


def _diversity_batch() -> list[CandidateTrack]:
    return [
        _candidate(title="One", release_year=CURRENT_YEAR),
        _candidate(title="Two", release_year=CURRENT_YEAR - 10),
        _candidate(title="Three"),
        _candidate(artist="Ride", title="Vapour Trail", release_year=1900),
    ]


def test_diversity_overflow_moves_to_the_tail():
    ranked = rank(_diversity_batch(), _directives(), RankerContext(), None, CURRENT_YEAR)
    assert [c.title for c in ranked] == ["One", "Two", "Vapour Trail", "Three"]


def test_focus_artist_is_exempt_from_the_diversity_cap():
    focus = ResolvedArtist(query="Slowdive", resolved=True, canonical_name="Slowdive")
    ranked = rank(_diversity_batch(), _directives(), RankerContext(), focus, CURRENT_YEAR)
    assert [c.title for c in ranked] == ["One", "Two", "Three", "Vapour Trail"]


def _cross_script_batch(third_artist: str) -> list[CandidateTrack]:
    """Three tracks by one artist plus a lower-scoring track by another, so the
    §11 cap's tail move is visible in the output order."""
    return [
        _candidate(artist="Tokyo Tefutefu", title="One", release_year=CURRENT_YEAR),
        _candidate(artist="Tokyo Tefutefu", title="Two", release_year=CURRENT_YEAR - 10),
        _candidate(artist=third_artist, title="Three"),
        _candidate(artist="Ride", title="Vapour Trail", release_year=1900),
    ]


def test_focus_exemption_holds_when_the_catalog_credits_the_other_script():
    """§5.3: MB resolved the focus to its native-script name, so the exact key
    matches none of the romanized credits and the cap would exile the focus
    artist's own third track to the tail."""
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


def test_diversity_counts_two_spellings_of_one_artist_together():
    """No focus: the cap is per artist, not per spelling, so the third track
    overflows to the tail even though the catalog credited it natively while
    the first two came back romanized."""
    ranked = rank(
        _cross_script_batch("TOKYOてふてふ"),
        _directives(),
        RankerContext(),
        None,
        CURRENT_YEAR,
    )
    assert [c.title for c in ranked] == ["One", "Two", "Vapour Trail", "Three"]


# Three artist spellings on one romanization, forced through the `_alias` seam
# for the reason given in tests/test_alias_index.py: which strings collide is
# pykakasi/pypinyin dictionary data, not behaviour of ours. Every other key
# keeps its own alias, so the unrelated low scorer below still counts separately
# and the tail move stays visible.
_COLLIDING_ARTISTS = {
    normalize_dedup_key(name): "natsume" for name in ("Natsume", "夏目", "奈津目")
}


class _CollidingArtistIndex(ArtistAliasIndex):
    _alias = staticmethod(lambda key: _COLLIDING_ARTISTS.get(key, key))


@pytest.fixture
def colliding_romanization(monkeypatch):
    """The diversity/focus index, built here in the ranker."""
    monkeypatch.setattr(ranker_v2, "ArtistAliasIndex", _CollidingArtistIndex)


@pytest.fixture
def colliding_profile_romanization(monkeypatch):
    """The core and exposure indexes, built in constraints.model."""
    monkeypatch.setattr(model, "ArtistAliasIndex", _CollidingArtistIndex)


def _crowded_batch(*artists: str) -> list[CandidateTrack]:
    """One track per artist in score order, plus a lower-scoring track by an
    uncontested artist so a cap overflow is visible as a tail move."""
    years = (CURRENT_YEAR, CURRENT_YEAR - 10, None)
    return [
        _candidate(artist=artist, title=title, release_year=year)
        for artist, title, year in zip(artists, ("One", "Two", "Three"), years)
    ] + [_candidate(artist="Ride", title="Vapour Trail", release_year=1900)]


def test_a_latin_credit_cannot_merge_two_natives_onto_one_counter(
    colliding_romanization,
):
    """The ordering the incremental index could not see: the romanized credit is
    scored first, so registering as we counted left it the only key on file and
    each native folded onto it in turn — three artists on one counter, and the
    third track exiled to the tail."""
    ranked = rank(
        _crowded_batch("Natsume", "夏目", "奈津目"),
        _directives(),
        RankerContext(),
        None,
        CURRENT_YEAR,
    )
    assert [c.title for c in ranked] == ["One", "Two", "Three", "Vapour Trail"]


def test_a_latin_credit_still_folds_onto_the_one_native_it_names(
    colliding_romanization,
):
    """Same ordering, nothing else contesting the romanization: one counter, so
    the artist's third track still overflows to the tail."""
    ranked = rank(
        _crowded_batch("Natsume", "夏目", "夏目"),
        _directives(),
        RankerContext(),
        None,
        CURRENT_YEAR,
    )
    assert [c.title for c in ranked] == ["One", "Two", "Vapour Trail", "Three"]


def test_focus_exemption_is_refused_when_the_romanization_is_crowded(
    colliding_romanization,
):
    """§5.3: the romanized credit could be either native artist, so it is not
    proof of the focus artist's identity and must not inherit the cap exemption.
    The incremental index granted it, having registered only the focus key
    before the first candidate."""
    focus = ResolvedArtist(query="Natsume", resolved=True, canonical_name="夏目")
    ranked = rank(
        [
            _candidate(artist="Natsume", title="One", release_year=CURRENT_YEAR),
            _candidate(artist="Natsume", title="Two", release_year=CURRENT_YEAR - 10),
            _candidate(artist="Natsume", title="Three"),
            _candidate(artist="奈津目", title="Four", release_year=1900),
        ],
        _directives(),
        RankerContext(),
        focus,
        CURRENT_YEAR,
    )
    assert [c.title for c in ranked] == ["One", "Two", "Four", "Three"]


# -- §11 core / exposure under a crowded romanization ----------------------
#
# The profile pools are candidate-blind on their own — one key per
# romanization however many credits arrive — so the same crowd rule decides
# whether a credit is the profile's artist. Baseline for these: 0.05, the
# unknown-year recency term alone (see the genre-term tests above).

def test_a_crowded_romanization_earns_no_core_bonus(colliding_profile_romanization):
    """Neither native is provably the core artist, so neither is credited as
    one — the bonus would be as likely to land on the unrelated artist."""
    ranked = rank(
        [
            _candidate(artist="夏目", genres=["indie"]),
            _candidate(artist="奈津目", genres=["indie"]),
        ],
        _directives(),
        RankerContext(core_artist_keys={normalize_dedup_key("Natsume")}),
        None,
        CURRENT_YEAR,
    )
    assert [c.rank_score for c in ranked] == [pytest.approx(0.05)] * 2


def test_the_one_credit_a_core_key_names_earns_the_bonus(colliding_profile_romanization):
    score = _score_of(
        _candidate(artist="夏目", genres=["indie"]),
        _directives(),
        RankerContext(core_artist_keys={normalize_dedup_key("Natsume")}),
    )
    assert score == pytest.approx(0.15)  # 0.05 + W_CORE·1.0


def test_a_crowded_romanization_takes_no_exposure_penalty(colliding_profile_romanization):
    ranked = rank(
        [
            _candidate(artist="夏目", genres=["indie"]),
            _candidate(artist="奈津目", genres=["indie"]),
        ],
        _directives(),
        RankerContext(artist_exposure={normalize_dedup_key("Natsume"): 10}),
        None,
        CURRENT_YEAR,
    )
    assert [c.rank_score for c in ranked] == [pytest.approx(0.05)] * 2


def test_the_one_credit_an_exposure_key_names_takes_the_penalty(
    colliding_profile_romanization,
):
    score = _score_of(
        _candidate(artist="夏目", genres=["indie"]),
        _directives(),
        RankerContext(artist_exposure={normalize_dedup_key("Natsume"): 10}),
    )
    assert score == pytest.approx(-0.10)  # 0.05 − W_EXPOSURE·1.0


def test_rank_returns_every_candidate_for_the_k_pool_slice():
    candidates = [_candidate(artist=f"Artist {i}", genres=["indie"]) for i in range(20)]
    ranked = rank(candidates, _directives(), RankerContext(), None, CURRENT_YEAR)
    assert len(ranked) == 20
    assert ranker_v2.K_POOL == 15


# -- §5.10 empty profile ---------------------------------------------------

def test_empty_profile_neutralizes_profile_dependent_terms():
    candidate = _candidate(genres=["shoegaze"])
    neutral = _score_of(candidate, _directives(), RankerContext())
    populated = _score_of(
        _candidate(genres=["shoegaze"]),
        _directives(),
        RankerContext(profile_genres=["shoegaze"], core_artist_keys={"slowdive"}),
    )
    assert neutral == pytest.approx(0.05)
    assert populated == pytest.approx(0.70)
