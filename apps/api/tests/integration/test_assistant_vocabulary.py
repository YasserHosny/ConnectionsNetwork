"""load_vocabulary against a real database, as the admin, under row-level security.

Skipped unless TEST_DATABASE_URL is set (CI always sets it).
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from integration.helpers import NetworkFixture, drop_network, make_network, make_tag

from connections_api import db
from connections_api.modules.assistant.prompt import VocabSkill, Vocabulary
from connections_api.modules.assistant.vocabulary import load_vocabulary

DSN = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
def networks() -> Iterator[tuple[NetworkFixture, NetworkFixture]]:
    with db.connect(DSN, autocommit=True) as conn:
        mine, other = make_network(conn, name="Mine"), make_network(conn, name="Other")
        yield mine, other
        drop_network(conn, mine)
        drop_network(conn, other)


def _load(network: NetworkFixture) -> Vocabulary:
    with db.user_tx(network.admin_claims, DSN) as conn:
        return load_vocabulary(conn)


def test_aliases_resolve_to_their_canonical_skill_at_any_depth(
    networks: tuple[NetworkFixture, NetworkFixture],
) -> None:
    mine, _ = networks
    with db.connect(DSN, autocommit=True) as conn:
        backend = make_tag(conn, mine.network_id, "skill", "Backend", category="technical")
        arabic = make_tag(
            conn, mine.network_id, "skill", "باك إند", category="technical", alias_of=backend
        )
        make_tag(conn, mine.network_id, "skill", "back-end", category="technical", alias_of=arabic)
        make_tag(conn, mine.network_id, "skill", "Marketing", category="business")

    skills = _load(mine).skills

    assert skills == [
        VocabSkill(label="Backend", category="technical", aliases=["back-end", "باك إند"]),
        VocabSkill(label="Marketing", category="business", aliases=[]),
    ]


def test_skills_and_aliases_are_sorted_by_label(
    networks: tuple[NetworkFixture, NetworkFixture],
) -> None:
    mine, _ = networks
    with db.connect(DSN, autocommit=True) as conn:
        zeta = make_tag(conn, mine.network_id, "skill", "Zeta", category="business")
        for alias in ("zz", "aa", "mm"):
            make_tag(conn, mine.network_id, "skill", alias, category="business", alias_of=zeta)
        make_tag(conn, mine.network_id, "skill", "Alpha", category="technical")

    skills = _load(mine).skills

    assert [s.label for s in skills] == ["Alpha", "Zeta"]
    assert skills[1].aliases == ["aa", "mm", "zz"]


def test_other_networks_tags_are_invisible(
    networks: tuple[NetworkFixture, NetworkFixture],
) -> None:
    mine, other = networks
    with db.connect(DSN, autocommit=True) as conn:
        make_tag(conn, mine.network_id, "skill", "Mine skill", category="technical")
        make_tag(conn, mine.network_id, "industry", "Mine industry")
        theirs = make_tag(conn, other.network_id, "skill", "Their skill", category="technical")
        make_tag(
            conn, other.network_id, "skill", "their alias", category="technical", alias_of=theirs
        )
        make_tag(conn, other.network_id, "industry", "Their industry")

    assert _load(mine) == Vocabulary(
        skills=[VocabSkill(label="Mine skill", category="technical", aliases=[])],
        industries=["Mine industry"],
    )


def test_industries_are_canonical_labels(
    networks: tuple[NetworkFixture, NetworkFixture],
) -> None:
    mine, _ = networks
    with db.connect(DSN, autocommit=True) as conn:
        fintech = make_tag(conn, mine.network_id, "industry", "Fintech")
        make_tag(conn, mine.network_id, "industry", "financial technology", alias_of=fintech)
        make_tag(conn, mine.network_id, "industry", "Agriculture")

    assert _load(mine).industries == ["Agriculture", "Fintech"]


def test_an_empty_network_has_an_empty_vocabulary(
    networks: tuple[NetworkFixture, NetworkFixture],
) -> None:
    mine, _ = networks
    assert _load(mine) == Vocabulary(skills=[], industries=[])


def test_an_alias_cycle_is_skipped_and_does_not_hang(
    networks: tuple[NetworkFixture, NetworkFixture],
) -> None:
    mine, _ = networks
    with db.connect(DSN, autocommit=True) as conn:
        a = make_tag(conn, mine.network_id, "skill", "Cycle A", category="technical")
        b = make_tag(conn, mine.network_id, "skill", "Cycle B", category="technical", alias_of=a)
        conn.execute("update tag set alias_of_tag_id = %s where id = %s", (b, a))
        make_tag(conn, mine.network_id, "skill", "Fine", category="technical")

    assert _load(mine).skills == [VocabSkill(label="Fine", category="technical", aliases=[])]


def test_a_chain_deeper_than_the_cap_is_skipped(
    networks: tuple[NetworkFixture, NetworkFixture],
) -> None:
    mine, _ = networks
    with db.connect(DSN, autocommit=True) as conn:
        parent = make_tag(conn, mine.network_id, "skill", "Root", category="technical")
        for depth in range(1, 26):
            parent = make_tag(
                conn,
                mine.network_id,
                "skill",
                f"Level {depth:02}",
                category="technical",
                alias_of=parent,
            )

    (skill,) = _load(mine).skills

    assert skill.label == "Root"
    assert "Level 01" in skill.aliases
    assert "Level 20" in skill.aliases
    assert "Level 25" not in skill.aliases
