"""POST /api/v1/assistant/card-draft against a real database, as the admin, under RLS.

The request carries a real (HS256, test-secret) admin token, so it passes current_admin and
user_tx as in production. The gateway and the bucket are fakes (the dependency overrides);
the `card_upload` rows are real. Fixture rows are written as the superuser, outside RLS.

Skipped unless TEST_DATABASE_URL is set (CI always sets it).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from httpx import Response
from integration.helpers import (
    NetworkFixture,
    drop_network,
    make_member,
    make_network,
    make_person,
    token_for,
)

from connections_api import db
from connections_api.main import create_app
from connections_api.modules.assistant.card_uploads import (
    ExpiredUpload,
    create_upload,
    delete_uploads,
    expired_uploads,
)
from connections_api.modules.assistant.gateway import AssistantError
from connections_api.modules.assistant.router import get_gateway, get_storage
from connections_api.modules.assistant.schemas import Budget, GatewayResult

DSN = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL is not set")

URL = "/api/v1/assistant/card-draft"
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 16


class FakeLlm:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def complete(self, **kwargs: object) -> GatewayResult:
        if self.error is not None:
            raise self.error
        return GatewayResult(
            output={"changes": {"nameLatin": "Sara"}, "reply": "", "declined": []},
            budget=Budget(used_usd=0.0, cap_usd=10.0, warning=False),
        )


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data

    def delete_prefix(self, prefix: str) -> None:
        for key in [k for k in self.objects if k.startswith(prefix + "/")]:
            del self.objects[key]


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[Any]]:
    with db.connect(DSN, autocommit=True) as connection:
        yield connection


@pytest.fixture
def network(conn: psycopg.Connection[Any]) -> Iterator[NetworkFixture]:
    fixture = make_network(conn)
    yield fixture
    drop_network(conn, fixture)


@pytest.fixture
def other_network(conn: psycopg.Connection[Any]) -> Iterator[NetworkFixture]:
    fixture = make_network(conn, name="Other network")
    yield fixture
    drop_network(conn, fixture)


def client_for(claims: dict[str, str], llm: FakeLlm, storage: FakeStorage) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_gateway] = lambda: llm
    app.dependency_overrides[get_storage] = lambda: storage
    return TestClient(app, headers={"Authorization": f"Bearer {token_for(claims)}"})


def post(client: TestClient) -> Response:
    return client.post(
        URL,
        files={
            "front": ("front.jpg", JPEG + b"front", "image/jpeg"),
            "back": ("back.jpg", JPEG + b"back", "image/jpeg"),
            "thumb": ("thumb.jpg", JPEG + b"thumb", "image/jpeg"),
        },
        data={"payload": json.dumps({"form": {}, "mode": "add"})},
    )


def rows(conn: psycopg.Connection[Any], network: NetworkFixture) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select id, has_back, created_by_person_id from card_upload where network_id = %s",
        (network.network_id,),
    ).fetchall()


def old_upload(conn: psycopg.Connection[Any], network: NetworkFixture, hours: int) -> UUID:
    row = conn.execute(
        "insert into card_upload (network_id, has_back, created_at)"
        " values (%s, false, now() - make_interval(hours => %s)) returning id",
        (network.network_id, hours),
    ).fetchone()
    assert row is not None
    return row[0]


def test_a_scan_leaves_one_pending_upload_row_and_its_objects(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, FakeLlm(), storage)

    r = post(client)

    assert r.status_code == 200
    upload_id = UUID(r.json()["card_upload_id"])
    assert rows(conn, network) == [(upload_id, True, network.admin_person_id)]
    prefix = f"{network.network_id}/pending/{upload_id}"
    assert sorted(storage.objects) == [f"{prefix}/{s}.jpg" for s in ("back", "front", "thumb")]


def test_a_failed_scan_leaves_no_row_and_no_objects(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    storage = FakeStorage()
    error = AssistantError(502, "assistant_failed", "The assistant could not answer.")
    client = client_for(network.admin_claims, FakeLlm(error=error), storage)

    r = post(client)

    assert r.status_code == 502
    assert rows(conn, network) == []
    assert storage.objects == {}


def test_a_scan_deletes_this_networks_uploads_older_than_a_day(  # Review Focus 2
    conn: psycopg.Connection[Any], network: NetworkFixture, other_network: NetworkFixture
) -> None:
    stale = old_upload(conn, network, 25)
    fresh = old_upload(conn, network, 23)
    theirs = old_upload(conn, other_network, 25)
    storage = FakeStorage()
    for upload_id, net in ((stale, network), (fresh, network), (theirs, other_network)):
        storage.objects[f"{net.network_id}/pending/{upload_id}/front.jpg"] = JPEG
    client = client_for(network.admin_claims, FakeLlm(), storage)

    r = post(client)

    assert r.status_code == 200
    new_id = UUID(r.json()["card_upload_id"])
    assert {row[0] for row in rows(conn, network)} == {fresh, new_id}
    assert [row[0] for row in rows(conn, other_network)] == [theirs]
    assert f"{network.network_id}/pending/{stale}/front.jpg" not in storage.objects
    assert f"{network.network_id}/pending/{fresh}/front.jpg" in storage.objects
    assert f"{other_network.network_id}/pending/{theirs}/front.jpg" in storage.objects


def test_a_scan_sweeps_at_most_the_two_oldest_expired_uploads(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    """The sweep runs before the gateway call, so it is capped: a backlog drains over later
    scans (each adds one upload and removes up to two)."""
    oldest, older, old = (old_upload(conn, network, hours) for hours in (40, 30, 25))
    client = client_for(network.admin_claims, FakeLlm(), FakeStorage())

    r = post(client)

    assert r.status_code == 200
    new_id = UUID(r.json()["card_upload_id"])
    assert {row[0] for row in rows(conn, network)} == {old, new_id}
    assert {oldest, older}.isdisjoint(row[0] for row in rows(conn, network))


def claimed_upload(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    *,
    hours: int,
    claimed_hours: int,
    card_prefix: str,
) -> UUID:
    """An upload a Save claimed `claimed_hours` ago and never finished (the API stopped)."""
    row = conn.execute(
        "insert into card_upload (network_id, has_back, created_at, claimed_at, card_prefix)"
        " values (%s, false, now() - make_interval(hours => %s),"
        "         now() - make_interval(hours => %s), %s) returning id",
        (network.network_id, hours, claimed_hours, card_prefix),
    ).fetchone()
    assert row is not None
    return row[0]


def test_a_scan_sweeps_a_save_that_never_finished(  # Review Focus 2
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    card_prefix = f"{network.network_id}/{uuid4()}/{uuid4()}"
    stuck = claimed_upload(conn, network, hours=25, claimed_hours=2, card_prefix=card_prefix)
    storage = FakeStorage()
    storage.objects[f"{network.network_id}/pending/{stuck}/thumb.jpg"] = JPEG
    storage.objects[f"{card_prefix}/front.jpg"] = JPEG
    client = client_for(network.admin_claims, FakeLlm(), storage)

    r = post(client)

    assert r.status_code == 200
    assert stuck not in {row[0] for row in rows(conn, network)}
    assert not [
        k
        for k in storage.objects
        if k.startswith((card_prefix, f"{network.network_id}/pending/{stuck}"))
    ]


def test_a_scan_leaves_a_save_in_progress_alone(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    card_prefix = f"{network.network_id}/{uuid4()}/{uuid4()}"
    busy = claimed_upload(conn, network, hours=25, claimed_hours=0, card_prefix=card_prefix)
    storage = FakeStorage()
    storage.objects[f"{card_prefix}/front.jpg"] = JPEG
    client = client_for(network.admin_claims, FakeLlm(), storage)

    assert post(client).status_code == 200

    assert busy in {row[0] for row in rows(conn, network)}
    assert f"{card_prefix}/front.jpg" in storage.objects


def test_the_sweep_never_deletes_a_saved_card_or_another_networks_folder(
    conn: psycopg.Connection[Any], network: NetworkFixture, other_network: NetworkFixture
) -> None:
    person = make_person(conn, network.network_id)
    saved = f"{network.network_id}/{person}/{uuid4()}"
    conn.execute(
        "insert into person_card (network_id, person_id, upload_prefix, has_back)"
        " values (%s, %s, %s, false)",
        (network.network_id, person, saved),
    )
    foreign = f"{other_network.network_id}/{uuid4()}/{uuid4()}"
    named = claimed_upload(conn, network, hours=25, claimed_hours=2, card_prefix=saved)
    outside = claimed_upload(conn, network, hours=25, claimed_hours=2, card_prefix=foreign)
    storage = FakeStorage()
    storage.objects[f"{saved}/front.jpg"] = JPEG
    storage.objects[f"{foreign}/front.jpg"] = JPEG
    client = client_for(network.admin_claims, FakeLlm(), storage)

    assert post(client).status_code == 200

    assert {named, outside}.isdisjoint(row[0] for row in rows(conn, network))
    assert f"{saved}/front.jpg" in storage.objects
    assert f"{foreign}/front.jpg" in storage.objects


def test_a_member_cannot_scan(conn: psycopg.Connection[Any], network: NetworkFixture) -> None:
    storage = FakeStorage()
    client = client_for(make_member(conn, network), FakeLlm(), storage)

    r = post(client)

    assert r.status_code == 403
    assert rows(conn, network) == []
    assert storage.objects == {}


def test_the_helpers_see_only_the_callers_network_under_rls(
    conn: psycopg.Connection[Any], network: NetworkFixture, other_network: NetworkFixture
) -> None:
    theirs = old_upload(conn, other_network, 30)
    with db.user_tx(network.admin_claims, DSN) as tx:
        mine = create_upload(
            tx,
            network_id=network.network_id,
            created_by=network.admin_person_id,
            has_back=False,
        )
    stale = old_upload(conn, network, 30)

    with db.user_tx(network.admin_claims, DSN) as tx:
        # Even asked for the other network by id, RLS shows only the caller's own rows.
        assert expired_uploads(tx, other_network.network_id) == []
        assert expired_uploads(tx, network.network_id) == [ExpiredUpload(stale, None)]
        delete_uploads(tx, [stale, theirs])

    assert [row[0] for row in rows(conn, network)] == [mine]
    assert [row[0] for row in rows(conn, other_network)] == [theirs]
