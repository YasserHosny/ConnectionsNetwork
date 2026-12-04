"""The Python twin of SQL normalize_text; the database parity check is in the integration suite."""

from __future__ import annotations

import pytest

from connections_api.modules.assistant.text import normalize


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("أحمد", "احمد"),
        ("إحمد", "احمد"),
        ("آحمد", "احمد"),
        ("ٱحمد", "احمد"),
        ("عيادة", "عياده"),
        ("مصطفى", "مصطفي"),
        ("مؤمن", "مومن"),
        ("عائشة", "عايشه"),
        ("Backend ", "backend"),
        ("BACKEND", "backend"),
        ("مُحَمَّد", "محمد"),
        ("الـبـاك", "الباك"),
        ("a  b", "a b"),
        ("a\t\n\r\f\v b", "a b"),
        ("a b", "a b"),
    ],
)
def test_normalize_folds_like_the_database(a: str, b: str) -> None:
    assert normalize(a) == normalize(b)


def test_normalize_trims_and_collapses() -> None:
    assert normalize("  \t Ahmed \n  Ali  ") == "ahmed ali"


def test_normalize_empty_stays_empty() -> None:
    assert normalize("") == ""
    assert normalize("   ") == ""


def test_normalize_keeps_distinct_names_distinct() -> None:
    assert normalize("أحمد") != normalize("محمد")
