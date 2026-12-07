"""card_upload and person_card: migration 20261207000002_person_cards.sql.

Card images are for the network's admins only: no member policy exists on either table, so a
member sees nothing, not even the cards of the person they have claimed. Fixtures are written as
the superuser (outside RLS); every assertion about access runs inside ``db.user_tx``.

Skipped unless TEST_DATABASE_URL is set. CI always sets it, so there an unreachable or
unprepared database fails these tests rather than hollowing out the suite.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from integration.helpers import (
    NetworkFixture,
    drop_network,
    make_member,
    make_network,
    make_person,
)
from psycopg import errors

from connections_api import db

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL is not set"
)

DSN = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[Any]]:
    """The superuser connection the fixtures are written through."""
    with db.connect(DSN, autocommit=True) as connection:
        yield connection


@pytest.fixture
def network(conn: psycopg.Connection[Any]) -> Iterator[NetworkFixture]:
    fixture = make_network(conn)
    yield fixture
    drop_network(conn, fixture)


def _card(conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID) -> UUID:
    card_id = uuid4()
    conn.execute(
        "insert into person_card (id, network_id, person_id, upload_prefix, has_back,"
        "                         created_by_person_id)"
        " values (%s, %s, %s, %s, true, %s)",
        (
            card_id,
            network.network_id,
            person,
            f"{network.network_id}/{person}/{card_id}",
            network.admin_person_id,
        ),
    )
    return card_id


def _upload(conn: psycopg.Connection[Any], network: NetworkFixture) -> UUID:
    row = conn.execute(
        "insert into card_upload (network_id, has_back, created_by_person_id)"
        " values (%s, false, %s) returning id",
        (network.network_id, network.admin_person_id),
    ).fetchone()
    assert row is not None
    return row[0]


def _count(tx: psycopg.Connection[Any], table: str) -> int:
    row = tx.execute(f"select count(*) from {table}").fetchone()  # noqa: S608 - fixed names
    assert row is not None
    return row[0]


def test_admin_inserts_and_selects_both_tables(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    person = make_person(conn, network.network_id, name_latin="Carded")
    upload_id, card_id = uuid4(), uuid4()

    with db.user_tx(network.admin_claims, dsn=DSN) as tx:
        tx.execute(
            "insert into card_upload (id, network_id, has_back, created_by_person_id)"
            " values (%s, %s, false, %s)",
            (upload_id, network.network_id, network.admin_person_id),
        )
        tx.execute(
            "insert into person_card (id, network_id, person_id, upload_prefix, has_back)"
            " values (%s, %s, %s, %s, true)",
            (card_id, network.network_id, person, f"{network.network_id}/{person}/{card_id}"),
        )

    with db.user_tx(network.admin_claims, dsn=DSN) as tx:
        upload = tx.execute(
            "select has_back, created_at is not null from card_upload where id = %s", (upload_id,)
        ).fetchone()
        card = tx.execute(
            "select person_id, has_back, scanned_at is not null, created_by_person_id"
            " from person_card where id = %s",
            (card_id,),
        ).fetchone()
    assert upload == (False, True)
    assert card == (person, True, True, None)


def test_member_sees_no_card_not_even_of_their_claimed_person(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    member = make_member(conn, network)
    claimed = UUID(member["person_id"])
    other = make_person(conn, network.network_id, name_latin="Other")
    _card(conn, network, claimed)
    _card(conn, network, other)
    _upload(conn, network)

    with db.user_tx(network.admin_claims, dsn=DSN) as tx:
        assert _count(tx, "person_card") == 2
        assert _count(tx, "card_upload") == 1

    with db.user_tx(member, dsn=DSN) as tx:
        assert _count(tx, "person_card") == 0
        assert _count(tx, "card_upload") == 0


def test_member_cannot_write_either_table(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    member = make_member(conn, network)
    claimed = UUID(member["person_id"])
    card_id = _card(conn, network, claimed)

    with pytest.raises(errors.InsufficientPrivilege, match="row-level security"):
        with db.user_tx(member, dsn=DSN) as tx:
            tx.execute(
                "insert into card_upload (network_id, has_back) values (%s, false)",
                (network.network_id,),
            )
    with pytest.raises(errors.InsufficientPrivilege, match="row-level security"):
        with db.user_tx(member, dsn=DSN) as tx:
            tx.execute(
                "insert into person_card (network_id, person_id, upload_prefix, has_back)"
                " values (%s, %s, 'x', false)",
                (network.network_id, claimed),
            )
    with db.user_tx(member, dsn=DSN) as tx:
        assert tx.execute("delete from person_card where id = %s", (card_id,)).rowcount == 0
    row = conn.execute("select count(*) from person_card where id = %s", (card_id,)).fetchone()
    assert row == (1,)


def test_another_networks_admin_sees_and_writes_nothing(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    other = make_network(conn)
    try:
        person = make_person(conn, network.network_id, name_latin="Carded")
        _card(conn, network, person)
        _upload(conn, network)

        with db.user_tx(other.admin_claims, dsn=DSN) as tx:
            assert _count(tx, "person_card") == 0
            assert _count(tx, "card_upload") == 0
        # A card for a person of another network is refused by the network-scoped foreign key.
        with pytest.raises(errors.ForeignKeyViolation):
            conn.execute(
                "insert into person_card (network_id, person_id, upload_prefix, has_back)"
                " values (%s, %s, 'x', false)",
                (other.network_id, person),
            )
    finally:
        drop_network(conn, other)


def test_deleting_a_person_deletes_their_cards(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    person = make_person(conn, network.network_id, name_latin="Carded")
    keeper = make_person(conn, network.network_id, name_latin="Keeper")
    _card(conn, network, person)
    _card(conn, network, keeper)

    conn.execute("delete from person where id = %s", (person,))

    rows = conn.execute(
        "select person_id from person_card where network_id = %s", (network.network_id,)
    ).fetchall()
    assert rows == [(keeper,)]


def test_deleting_the_creator_keeps_the_card_and_the_upload(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    creator = make_person(conn, network.network_id, name_latin="Creator")
    person = make_person(conn, network.network_id, name_latin="Carded")
    card_id, upload_id = uuid4(), uuid4()
    conn.execute(
        "insert into person_card (id, network_id, person_id, upload_prefix, has_back,"
        "                         created_by_person_id) values (%s, %s, %s, 'x', false, %s)",
        (card_id, network.network_id, person, creator),
    )
    conn.execute(
        "insert into card_upload (id, network_id, has_back, created_by_person_id)"
        " values (%s, %s, false, %s)",
        (upload_id, network.network_id, creator),
    )

    conn.execute("delete from person where id = %s", (creator,))

    assert conn.execute(
        "select created_by_person_id from person_card where id = %s", (card_id,)
    ).fetchone() == (None,)
    assert conn.execute(
        "select created_by_person_id from card_upload where id = %s", (upload_id,)
    ).fetchone() == (None,)


def test_merge_persons_moves_the_dropped_persons_cards(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    keep = make_person(conn, network.network_id, name_latin="Keep")
    drop = make_person(conn, network.network_id, name_latin="Drop")
    kept_card = _card(conn, network, keep)
    dropped_card = _card(conn, network, drop)

    with db.user_tx(network.admin_claims, dsn=DSN) as tx:
        tx.execute("select public.merge_persons(%s, %s)", (keep, drop))

    rows = conn.execute(
        "select id, person_id from person_card where network_id = %s", (network.network_id,)
    ).fetchall()
    assert sorted(rows) == sorted([(kept_card, keep), (dropped_card, keep)])


def test_merge_persons_refused_for_a_member_leaves_cards_alone(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    member = make_member(conn, network)
    keep = make_person(conn, network.network_id, name_latin="Keep")
    drop = make_person(conn, network.network_id, name_latin="Drop")
    card_id = _card(conn, network, drop)

    with pytest.raises(errors.InsufficientPrivilege):
        with db.user_tx(member, dsn=DSN) as tx:
            tx.execute("select public.merge_persons(%s, %s)", (keep, drop))

    assert conn.execute(
        "select person_id from person_card where id = %s", (card_id,)
    ).fetchone() == (drop,)
