"""assistant.text.normalize against SQL normalize_text, byte for byte.

Skipped unless TEST_DATABASE_URL is set (CI always sets it).
"""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from connections_api import db
from connections_api.modules.assistant.text import normalize

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL is not set"
)

SAMPLES = [
    "",
    " ",
    "أحمد",
    "إحمد آحمد ٱحمد",
    "فاطمة",
    "مصطفى",
    "مؤمن",
    "عائشة",
    "مُحَمَّد",
    "ً ٌ ٍ َ ُ ِ ّ ْ",
    "الـبـاك",
    "باك إند",
    "Backend ",
    "BACKEND Engineer",
    "Ahmed  Ali",
    "\t a \n b \r c \f d \v e ",
    "a b",
    "  a  ",
    "أحمد Ahmed   علي",
    "هاتف: ٠١٠٠٠٠٠٠٠٠٠",
    "ÉCOLE Ünïcode",
    "ΑΣ ΣΑΣ",
    "Ǆ ǅ ǆ",
    "Ⅷ ⅷ",
    # Characters whose lower() can differ between Python and Postgres.
    "İstanbul",
    "İ",
    "ẞ STRASSE",
    "ß",
    "ς Σ",
    "ᾈ",
    "K",
    "Å",
    "ǅ",
    "ŉ",
    "ﬃ",
    "İ̇",
    "𝐀 𝔸 A",
    "😀 Ahmed",
]


@pytest.fixture(scope="module")
def conn() -> Iterator[psycopg.Connection[Any]]:
    with db.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as connection:
        yield connection


@pytest.mark.parametrize("sample", SAMPLES)
def test_python_normalize_matches_sql_normalize_text(
    conn: psycopg.Connection[Any], sample: str
) -> None:
    row = conn.execute("select normalize_text(%s)", (sample,)).fetchone()
    assert row is not None
    assert normalize(sample) == row[0]


def test_every_assigned_code_point_agrees(conn: psycopg.Connection[Any]) -> None:
    """One character at a time, over everything Python's Unicode tables assign.

    Python's lower() context rule (final sigma) and U+0130 expansion are what _lower removes.
    Code points assigned only in a newer Unicode than Python's are left out: the database knows
    them and Python does not, and no name or skill label in practice uses them.
    """
    disagreements = []
    with conn.cursor() as cur:
        cur.execute(
            "select i, normalize_text(chr(i)) from generate_series(1, 1114111) i"
            " where i not between 55296 and 57343"
        )
        for code_point, sql_result in cur:
            char = chr(code_point)
            if unicodedata.category(char) != "Cn" and normalize(char) != sql_result:
                disagreements.append((hex(code_point), sql_result, normalize(char)))
    assert disagreements == []
