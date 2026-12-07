"""A person's cards against a real database, as the admin, under RLS.

POST/GET /api/v1/people/{person_id}/cards, GET .../cards/{card_id}/{side}, and the card objects a
person's deletion removes. The requests carry real (HS256, test-secret) tokens, so they pass
current_admin and user_tx as in production; the bucket is a fake (the get_storage override).
Fixture rows are written and read back as the superuser, outside RLS.

Skipped unless TEST_DATABASE_URL is set (CI always sets it).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit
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
from connections_api.shared.storage import StorageError, get_storage

DSN = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL is not set")

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 16


class FakeStorage:
    """The bucket as a dict. `fail_forward_move` names a side whose move out of pending fails;
    `fail_delete` makes every delete_prefix fail."""

    def __init__(self, *, fail_forward_move: str | None = None, fail_delete: bool = False) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_forward_move = fail_forward_move
        self.fail_delete = fail_delete
        self.deleted: list[str] = []

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data

    def get(self, key: str) -> bytes | None:
        return self.objects.get(key)

    def move(self, src: str, dst: str) -> None:
        forward = "/pending/" in src and "/pending/" not in dst
        if forward and dst.endswith(f"/{self.fail_forward_move}.jpg"):
            raise StorageError("move", "status 500")
        if src not in self.objects:
            raise StorageError("move", "status 404")
        self.objects[dst] = self.objects.pop(src)

    def delete_prefix(self, prefix: str) -> None:
        if self.fail_delete:
            raise StorageError("delete", "status 500")
        self.deleted.append(prefix)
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


@pytest.fixture
def person(conn: psycopg.Connection[Any], network: NetworkFixture) -> UUID:
    return make_person(conn, network.network_id, name_latin="Card Holder")


def client_for(claims: dict[str, str] | None, storage: FakeStorage | None) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_storage] = lambda: storage
    headers = {} if claims is None else {"Authorization": f"Bearer {token_for(claims)}"}
    return TestClient(app, headers=headers)


def pending_upload(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    storage: FakeStorage,
    *,
    has_back: bool = True,
    hours_old: int = 0,
) -> UUID:
    """A card_upload row and its pending objects, as card-draft leaves them."""
    row = conn.execute(
        "insert into card_upload (network_id, has_back, created_at, created_by_person_id)"
        " values (%s, %s, now() - make_interval(hours => %s), %s) returning id",
        (network.network_id, has_back, hours_old, network.admin_person_id),
    ).fetchone()
    assert row is not None
    upload_id: UUID = row[0]
    sides = ("front", "back", "thumb") if has_back else ("front", "thumb")
    for side in sides:
        storage.objects[f"{network.network_id}/pending/{upload_id}/{side}.jpg"] = (
            JPEG + side.encode()
        )
    return upload_id


def attach(client: TestClient, person_id: UUID, upload_id: UUID) -> Response:
    return client.post(f"/api/v1/people/{person_id}/cards", json={"upload_id": str(upload_id)})


def uploads(conn: psycopg.Connection[Any], network: NetworkFixture) -> list[UUID]:
    rows = conn.execute(
        "select id from card_upload where network_id = %s", (network.network_id,)
    ).fetchall()
    return [r[0] for r in rows]


def cards(conn: psycopg.Connection[Any], person_id: UUID) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select id, upload_prefix, has_back from person_card where person_id = %s",
        (person_id,),
    ).fetchall()


def person_exists(conn: psycopg.Connection[Any], person_id: UUID) -> bool:
    return conn.execute("select 1 from person where id = %s", (person_id,)).fetchone() is not None


# -- attach, list, serve ------------------------------------------------------------------------


def test_attach_then_list_then_each_sides_bytes(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    client = client_for(network.admin_claims, storage)

    r = attach(client, person, upload_id)

    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {"id", "scanned_at", "has_back"}
    assert body["has_back"] is True
    card_id = UUID(body["id"])
    prefix = f"{network.network_id}/{person}/{card_id}"
    assert cards(conn, person) == [(card_id, prefix, True)]
    assert uploads(conn, network) == []
    assert sorted(storage.objects) == [f"{prefix}/{s}.jpg" for s in ("back", "front", "thumb")]

    listed = client.get(f"/api/v1/people/{person}/cards")
    assert listed.status_code == 200
    assert listed.json() == [body]

    for side in ("front", "back", "thumb"):
        image = client.get(f"/api/v1/people/{person}/cards/{card_id}/{side}")
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/jpeg"
        assert image.headers["cache-control"] == "no-store"
        assert image.content == JPEG + side.encode()


def test_a_second_card_lists_first(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    first = attach(client, person, pending_upload(conn, network, storage)).json()
    second = attach(client, person, pending_upload(conn, network, storage, has_back=False)).json()

    listed = client.get(f"/api/v1/people/{person}/cards").json()

    assert [c["id"] for c in listed] == [second["id"], first["id"]]
    assert listed[0]["has_back"] is False
    assert datetime.fromisoformat(listed[0]["scanned_at"]) > datetime.fromisoformat(
        listed[1]["scanned_at"]
    )


def test_a_card_without_a_back_has_no_back_image(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    card = attach(client, person, pending_upload(conn, network, storage, has_back=False)).json()

    r = client.get(f"/api/v1/people/{person}/cards/{card['id']}/back")

    assert r.status_code == 404
    assert client.get(f"/api/v1/people/{person}/cards/{card['id']}/front").status_code == 200


def test_an_unknown_side_is_refused(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    card = attach(client, person, pending_upload(conn, network, storage)).json()

    r = client.get(f"/api/v1/people/{person}/cards/{card['id']}/side")

    assert r.status_code == 422


def test_a_missing_object_is_card_image_missing(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    card = attach(client, person, pending_upload(conn, network, storage)).json()
    del storage.objects[f"{network.network_id}/{person}/{card['id']}/front.jpg"]

    r = client.get(f"/api/v1/people/{person}/cards/{card['id']}/front")

    assert r.status_code == 404
    assert r.json()["code"] == "card_image_missing"


def test_an_unknown_card_or_a_card_of_another_person_is_not_found(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    card = attach(client, person, pending_upload(conn, network, storage)).json()
    someone_else = make_person(conn, network.network_id, name_latin="Someone Else")

    assert client.get(f"/api/v1/people/{person}/cards/{uuid4()}/front").status_code == 404
    r = client.get(f"/api/v1/people/{someone_else}/cards/{card['id']}/front")
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"


def test_attaching_an_expired_or_unknown_upload_is_not_found(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    expired = pending_upload(conn, network, storage, hours_old=25)
    client = client_for(network.admin_claims, storage)

    for upload_id in (expired, uuid4()):
        r = attach(client, person, upload_id)
        assert r.status_code == 404
        assert r.json()["code"] == "card_upload_not_found"
    assert cards(conn, person) == []
    # The expired upload is left for the 24-hour cleanup, objects and row.
    assert uploads(conn, network) == [expired]
    assert all("/pending/" in k for k in storage.objects)


def test_an_upload_attaches_once(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    client = client_for(network.admin_claims, storage)

    assert attach(client, person, upload_id).status_code == 201
    r = attach(client, person, upload_id)

    assert r.status_code == 404
    assert r.json()["code"] == "card_upload_not_found"
    assert len(cards(conn, person)) == 1


def test_attaching_to_an_unknown_person_keeps_the_upload(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    client = client_for(network.admin_claims, storage)

    r = attach(client, uuid4(), upload_id)

    assert r.status_code == 404
    assert r.json()["code"] == "not_found"
    assert uploads(conn, network) == [upload_id]


def test_a_failed_move_leaves_the_upload_pending_and_no_card(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage(fail_forward_move="back")
    upload_id = pending_upload(conn, network, storage)
    before = dict(storage.objects)
    client = client_for(network.admin_claims, storage)

    r = attach(client, person, upload_id)

    assert r.status_code == 503
    assert r.json()["code"] == "cards_unavailable"
    assert cards(conn, person) == []
    # The front moved before the back failed; it was moved back, so a retry can attach.
    assert storage.objects == before
    assert uploads(conn, network) == [upload_id]
    storage.fail_forward_move = None
    assert attach(client, person, upload_id).status_code == 201


def test_cards_answer_503_when_storage_is_not_configured(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    upload_id = pending_upload(conn, network, FakeStorage())
    client = client_for(network.admin_claims, None)

    r = attach(client, person, upload_id)

    assert r.status_code == 503
    assert r.json()["code"] == "cards_not_configured"
    assert uploads(conn, network) == [upload_id]


# -- who may see cards (Review Focus 5) ---------------------------------------------------------


def card_routes(
    client: TestClient, person_id: UUID, upload_id: UUID, card_id: UUID
) -> list[Response]:
    return [
        attach(client, person_id, upload_id),
        client.get(f"/api/v1/people/{person_id}/cards"),
        client.get(f"/api/v1/people/{person_id}/cards/{card_id}/front"),
    ]


def test_a_member_is_forbidden_even_on_their_own_person(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    admin = client_for(network.admin_claims, storage)
    member_claims = make_member(conn, network)
    own_person = UUID(member_claims["person_id"])
    card = attach(admin, own_person, pending_upload(conn, network, storage)).json()
    upload_id = pending_upload(conn, network, storage)
    member = client_for(member_claims, storage)

    for r in card_routes(member, own_person, upload_id, UUID(card["id"])):
        assert r.status_code == 403, r.text
    assert uploads(conn, network) == [upload_id]


def test_a_contributor_link_is_unauthenticated(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    admin = client_for(network.admin_claims, storage)
    card = attach(admin, person, pending_upload(conn, network, storage)).json()
    link = admin.post("/api/v1/links", json={"person_id": str(person)})
    assert link.status_code == 201, link.text
    link_token = urlsplit(link.json()["url"]).fragment
    upload_id = pending_upload(conn, network, storage)

    with_header = client_for(None, storage)
    with_header.headers["X-Contributor-Token"] = link_token
    as_bearer = client_for(None, storage)
    as_bearer.headers["Authorization"] = f"Bearer {link_token}"

    for client in (with_header, as_bearer):
        for r in card_routes(client, person, upload_id, UUID(card["id"])):
            assert r.status_code == 401, r.text
    assert uploads(conn, network) == [upload_id]


def test_another_networks_admin_finds_nothing(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    other_network: NetworkFixture,
    person: UUID,
) -> None:
    storage = FakeStorage()
    admin = client_for(network.admin_claims, storage)
    card = attach(admin, person, pending_upload(conn, network, storage)).json()
    their_upload = pending_upload(conn, other_network, storage)
    them = client_for(other_network.admin_claims, storage)

    for r in card_routes(them, person, their_upload, UUID(card["id"])):
        assert r.status_code == 404, r.text
    assert uploads(conn, other_network) == [their_upload]
    assert len(cards(conn, person)) == 1


def test_another_networks_upload_cannot_be_attached(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    other_network: NetworkFixture,
    person: UUID,
) -> None:
    storage = FakeStorage()
    theirs = pending_upload(conn, other_network, storage)
    admin = client_for(network.admin_claims, storage)

    r = attach(admin, person, theirs)

    assert r.status_code == 404
    assert r.json()["code"] == "card_upload_not_found"
    assert uploads(conn, other_network) == [theirs]


# -- deleting the person (Review Focus 3 and 4) -------------------------------------------------


def test_deleting_the_person_removes_their_card_objects(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    attach(client, person, pending_upload(conn, network, storage))
    attach(client, person, pending_upload(conn, network, storage, has_back=False))
    unrelated = pending_upload(conn, network, storage)
    pending_keys = {k for k in storage.objects if f"/pending/{unrelated}/" in k}

    r = client.delete(f"/api/v1/people/{person}")

    assert r.status_code == 204
    assert not person_exists(conn, person)
    assert cards(conn, person) == []
    assert set(storage.objects) == pending_keys


def test_a_failing_storage_still_deletes_the_person(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    attach(client, person, pending_upload(conn, network, storage))
    storage.fail_delete = True

    r = client.delete(f"/api/v1/people/{person}")

    assert r.status_code == 204
    assert not person_exists(conn, person)
    assert cards(conn, person) == []


def test_a_person_without_cards_is_deleted_when_storage_is_not_configured(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    r = client_for(network.admin_claims, None).delete(f"/api/v1/people/{person}")

    assert r.status_code == 204
    assert not person_exists(conn, person)


def test_a_refused_delete_removes_no_objects(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    attach(client, person, pending_upload(conn, network, storage))
    before = dict(storage.objects)

    r = client_for(network.admin_claims, storage).delete(
        f"/api/v1/people/{network.admin_person_id}"
    )

    assert r.status_code == 409
    assert storage.objects == before
    assert storage.deleted == []


def test_merge_then_delete_removes_the_merged_in_cards_objects(
    conn: psycopg.Connection[Any], network: NetworkFixture
) -> None:
    storage = FakeStorage()
    client = client_for(network.admin_claims, storage)
    a = make_person(conn, network.network_id, name_latin="Person A")
    b = make_person(conn, network.network_id, name_latin="Person B")
    card_a = attach(client, a, pending_upload(conn, network, storage)).json()
    card_b = attach(client, b, pending_upload(conn, network, storage)).json()
    a_prefix = f"{network.network_id}/{a}/{card_a['id']}"
    b_prefix = f"{network.network_id}/{b}/{card_b['id']}"

    merged = client.post("/api/v1/duplicates/merge", json={"keep": str(b), "drop": str(a)})
    assert merged.status_code == 200, merged.text
    # The merged-in card still lives under A's folder, and is served from there.
    assert {c[1] for c in cards(conn, b)} == {a_prefix, b_prefix}
    image = client.get(f"/api/v1/people/{b}/cards/{card_a['id']}/front")
    assert image.content == JPEG + b"front"

    r = client.delete(f"/api/v1/people/{b}")

    assert r.status_code == 204
    assert storage.objects == {}
    assert sorted(storage.deleted) == sorted([a_prefix, b_prefix])
