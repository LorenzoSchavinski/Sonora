"""`app.catalog.text_normalize` credit splitting and title qualifiers: a credit
is tried whole before its members and a lone "x" never splits a name; the
localized live / acoustic / remaster qualifiers reduce like the English ones.
"""
import pytest

from app.catalog.text_normalize import canonical_title, credit_names


@pytest.mark.parametrize(
    ("credit", "expected"),
    [
        ("Zé Neto & Cristiano", ["Zé Neto & Cristiano", "Zé Neto", "Cristiano"]),
        (
            "Natanzinho Lima,\xa0Mc Tato, Gabb MC",
            ["Natanzinho Lima, Mc Tato, Gabb MC", "Natanzinho Lima", "Mc Tato", "Gabb MC"],
        ),
        (
            "Anitta x J Balvin feat. Someone",
            ["Anitta x J Balvin feat. Someone", "Anitta", "J Balvin", "Someone"],
        ),
        ("Malcolm X x Big Y", ["Malcolm X x Big Y"]),
    ],
)
def test_credit_names_try_the_whole_credit_before_its_members(credit, expected):
    assert credit_names(credit) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Cadeira Cativa - Ao Vivo", "Cadeira Cativa"),
        ("Song (Versão Acústica)", "Song"),
        ("Song [Remasterizado 2010]", "Song"),
        ("Song (En Directo)", "Song"),
        ("Song (Reprise)", "Song (Reprise)"),
    ],
)
def test_localized_qualifiers_reduce_like_english(title, expected):
    assert canonical_title(title) == expected
