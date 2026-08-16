"""Role vocabulary (spec §13): frozen string values, formatter/parser
round-trips, and the gates/ranker staying on the shared constants."""
from app.services import candidate_roles, gates, ranker_v2


def test_fixed_role_values_are_frozen():
    assert candidate_roles.EXPLICIT_GENRE_MATCH == "explicit_genre_match"
    assert candidate_roles.UNVERIFIED_GENRE == "unverified_genre"
    assert candidate_roles.UNVERIFIED_COUNTRY == "unverified_country"
    assert candidate_roles.NOVELTY_CANDIDATE == "novelty_candidate"
    assert candidate_roles.MORE_BY_ARTIST == "more_by_artist"
    assert candidate_roles.TOPUP_LANE == "topup_lane"
    assert candidate_roles.VALIDATION_BACKFILL == "validation_backfill"


def test_country_match_round_trip():
    role = candidate_roles.country_match("BR")
    assert role == "country_match(BR)"
    assert candidate_roles.parse_country_match(role) == "BR"


def test_seed_neighbor_round_trip_keeps_parentheses_in_the_seed():
    role = candidate_roles.seed_neighbor("Sigur Rós (band)")
    assert role == "seed_neighbor(seed=Sigur Rós (band))"
    assert candidate_roles.parse_seed_neighbor(role) == "Sigur Rós (band)"


def test_parsers_reject_other_roles():
    assert candidate_roles.parse_country_match("explicit_genre_match") is None
    assert candidate_roles.parse_country_match("seed_neighbor(seed=X)") is None
    assert candidate_roles.parse_seed_neighbor("country_match(BR)") is None
    assert candidate_roles.parse_seed_neighbor("novelty_candidate") is None


def test_gates_and_ranker_import_the_shared_vocabulary():
    """The refactor's contract: no drifting duplicate literals."""
    assert gates.EXPLICIT_GENRE_MATCH is candidate_roles.EXPLICIT_GENRE_MATCH
    assert gates.country_match is candidate_roles.country_match
    assert ranker_v2.TOPUP_LANE is candidate_roles.TOPUP_LANE
    assert ranker_v2.UNVERIFIED_GENRE is candidate_roles.UNVERIFIED_GENRE
