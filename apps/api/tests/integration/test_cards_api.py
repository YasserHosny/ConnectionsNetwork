"""A person's cards against a real database, as the admin, under RLS.

POST/GET /api/v1/people/{person_id}/cards, GET .../cards/{card_id}/{side}, and the card objects a
person's deletion removes. The requests carry real (HS256, test-secret) tokens, so they pass
current_admin and user_tx as in production; the bucket is a fake (the get_storage override).
Fixture rows are written and read back as the superuser, outside RLS.

Skipped unless TEST_DATABASE_URL is set (CI always sets it).
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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
from connections_api.modules.assistant.card_uploads import release_upload
from connections_api.modules.cards import service as card_service
from connections_api.shared.logging import redact
from connections_api.shared.storage import StorageError, get_storage

DSN = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL is not set")

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 16


class FakeStorage:
    """The bucket as a dict. `fail_forward_move` names a side whose move out of pending fails;
    with `ambiguous` that move happens first and then reports a failure (a timeout after Storage
    moved it). `fail_back_move` fails every move into pending; `fail_delete` every delete. `on_move`
    runs before each move."""

    def __init__(
        self,
        *,
        fail_forward_move: str | None = None,
        ambiguous: bool = False,
        fail_back_move: bool = False,
        fail_delete: bool = False,
    ) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_forward_move = fail_forward_move
        self.ambiguous = ambiguous
        self.fail_back_move = fail_back_move
        self.fail_delete = fail_delete
        self.deleted: list[str] = []
        self.on_move: Callable[[str, str], None] | None = None

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data

    def get(self, key: str) -> bytes | None:
        return self.objects.get(key)

    def move(self, src: str, dst: str, *, missing_ok: bool = False) -> bool:
        if self.on_move is not None:
            self.on_move(src, dst)
        forward = "/pending/" in src and "/pending/" not in dst
        if not forward and self.fail_back_move:
            raise StorageError("move", "status 500")
        failing = forward and dst.endswith(f"/{self.fail_forward_move}.jpg")
        if failing and not self.ambiguous:
            raise StorageError("move", "status 500")
        if src not in self.objects:
            if missing_ok:
                return False
            raise StorageError("move", "status 404")
        self.objects[dst] = self.objects.pop(src)
        if failing:
            raise StorageError("move", "ReadTimeout")
        return True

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


def claim(conn: psycopg.Connection[Any], upload_id: UUID) -> tuple[Any, ...]:
    """(claimed, card_prefix) of the upload's row."""
    row = conn.execute(
        "select claimed_at is not null, card_prefix from card_upload where id = %s", (upload_id,)
    ).fetchone()
    assert row is not None
    return tuple(row)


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


def test_a_repeated_save_answers_with_the_same_card(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    client = client_for(network.admin_claims, storage)
    first = attach(client, person, upload_id)
    assert first.status_code == 201

    # The web lost the first answer and saves again.
    again = attach(client, person, upload_id)

    assert again.status_code == 201
    assert again.json() == first.json()
    assert len(cards(conn, person)) == 1
    someone_else = make_person(conn, network.network_id, name_latin="Someone Else")
    other = attach(client, someone_else, upload_id)
    assert other.status_code == 404
    assert other.json()["code"] == "card_upload_not_found"
    assert cards(conn, someone_else) == []


def test_the_claim_is_recorded_before_the_moves(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    capsys: pytest.CaptureFixture[str],
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    seen: list[tuple[Any, ...]] = []
    storage.on_move = lambda src, dst: seen.append(claim(conn, upload_id))
    client = client_for(network.admin_claims, storage)

    r = attach(client, person, upload_id)

    assert r.status_code == 201
    prefix = f"{network.network_id}/{person}/{r.json()['id']}"
    # Every move ran with the row claimed for this card's folder, which the sweep can find.
    assert len(seen) == 3
    assert all(claimed and card_prefix == prefix for claimed, card_prefix in seen)
    assert uploads(conn, network) == []
    # One JSON log line per record on stdout (configure_logging); the redaction filter may mask
    # digit runs inside an id, so the expected values go through it too.
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    claimed = [line for line in lines if line["message"] == "card attach claimed"]
    assert [(line["card_upload_id"], line["card_prefix"]) for line in claimed] == [
        (redact(str(upload_id)), redact(prefix))
    ]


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
    # The front moved before the back failed; it was moved back and the claim cleared, so a
    # retry can attach.
    assert storage.objects == before
    assert uploads(conn, network) == [upload_id]
    assert claim(conn, upload_id) == (False, None)
    storage.fail_forward_move = None
    assert attach(client, person, upload_id).status_code == 201


def test_a_move_that_failed_after_moving_is_moved_back_too(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage(fail_forward_move="back", ambiguous=True)
    upload_id = pending_upload(conn, network, storage)
    before = dict(storage.objects)
    client = client_for(network.admin_claims, storage)

    r = attach(client, person, upload_id)

    assert r.status_code == 503
    # The back reached the card folder although its move reported a failure: it is back in
    # pending with the front, nothing is left under the person, and a retry attaches.
    assert storage.objects == before
    assert claim(conn, upload_id) == (False, None)
    storage.fail_forward_move = None
    assert attach(client, person, upload_id).status_code == 201


def test_an_upload_that_cannot_be_put_back_is_discarded(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage(fail_forward_move="back", fail_back_move=True)
    upload_id = pending_upload(conn, network, storage)
    client = client_for(network.admin_claims, storage)

    r = attach(client, person, upload_id)

    assert r.status_code == 503
    assert storage.objects == {}
    assert uploads(conn, network) == []
    assert cards(conn, person) == []


def test_a_discard_that_cannot_delete_leaves_the_claim_for_the_sweep(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage(fail_forward_move="back", fail_back_move=True, fail_delete=True)
    upload_id = pending_upload(conn, network, storage)
    client = client_for(network.admin_claims, storage)

    r = attach(client, person, upload_id)

    assert r.status_code == 503
    claimed, card_prefix = claim(conn, upload_id)
    assert claimed
    assert card_prefix.startswith(f"{network.network_id}/{person}/")
    assert any(k.startswith(card_prefix + "/") for k in storage.objects)


def test_a_failed_insert_puts_the_upload_back(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    before = dict(storage.objects)

    def delete_person_mid_attach(src: str, dst: str) -> None:
        if dst.endswith("/thumb.jpg"):
            conn.execute("delete from person where id = %s", (person,))

    storage.on_move = delete_person_mid_attach
    client = client_for(network.admin_claims, storage)

    r = attach(client, person, upload_id)

    assert r.status_code == 404
    assert r.json()["code"] == "not_found"
    assert storage.objects == before
    assert claim(conn, upload_id) == (False, None)


def test_a_commit_error_after_the_card_was_saved_keeps_the_card(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The connection drops while COMMIT is answered, but the server did commit: the card stays
    where its row says, and the Save answers with it."""
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    finishing = {"now": False}
    real_finish, real_user_tx = card_service.finish_upload, db.user_tx

    def finish(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> bool:
        finishing["now"] = True
        return real_finish(tx, upload, prefix)

    @contextmanager
    def user_tx(claims: dict[str, str]) -> Iterator[psycopg.Connection[Any]]:
        with real_user_tx(claims) as tx:
            yield tx
        if finishing["now"]:  # committed; the client never heard back
            finishing["now"] = False
            raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(card_service, "finish_upload", finish)
    monkeypatch.setattr(db, "user_tx", user_tx)
    client = client_for(network.admin_claims, storage)

    r = attach(client, person, upload_id)

    assert r.status_code == 201, r.text
    [(card_id, prefix, has_back)] = cards(conn, person)
    assert r.json()["id"] == str(card_id)
    assert has_back
    assert uploads(conn, network) == []
    assert sorted(k for k in storage.objects if k.startswith(prefix + "/")) == [
        f"{prefix}/back.jpg",
        f"{prefix}/front.jpg",
        f"{prefix}/thumb.jpg",
    ]
    assert not any("/pending/" in k for k in storage.objects)


def test_a_commit_error_that_cannot_be_checked_undoes_nothing(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """COMMIT's answer is lost and so is the database: whether the card was saved cannot be
    told, so the objects stay in the card folder (a saved card keeps its images; an unsaved one
    is swept with its claimed row)."""
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    state = {"finishing": False, "down": False}
    real_finish, real_user_tx = card_service.finish_upload, db.user_tx

    def finish(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> bool:
        state["finishing"] = True
        return real_finish(tx, upload, prefix)

    @contextmanager
    def user_tx(claims: dict[str, str]) -> Iterator[psycopg.Connection[Any]]:
        if state["down"]:
            raise psycopg.OperationalError("connection refused")
        with real_user_tx(claims) as tx:
            yield tx
        if state["finishing"]:
            state["down"] = True
            raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(card_service, "finish_upload", finish)
    monkeypatch.setattr(db, "user_tx", user_tx)
    client = client_for(network.admin_claims, storage)

    with pytest.raises(psycopg.OperationalError):
        attach(client, person, upload_id)

    [(_, prefix, _)] = cards(conn, person)
    assert {k for k in storage.objects if k.startswith(prefix + "/")} == {
        f"{prefix}/{side}.jpg" for side in ("front", "back", "thumb")
    }
    assert not any("/pending/" in k for k in storage.objects)


# A COMMIT whose answer was lost may still land while the Save undoes its moves: the undo must
# then find the card and give its photos back, never delete them.

SIDES = ("front", "back", "thumb")


def land_the_commit(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID, upload_id: UUID
) -> str:
    """What a step-3 commit that went through does: the card row in, the upload row out."""
    _, prefix = claim(conn, upload_id)
    conn.execute(
        "insert into person_card (network_id, person_id, upload_prefix, has_back,"
        " created_by_person_id, card_upload_id) values (%s, %s, %s, true, %s, %s)",
        (network.network_id, person, prefix, network.admin_person_id, upload_id),
    )
    conn.execute("delete from card_upload where id = %s", (upload_id,))
    return str(prefix)


def failing_step_3(monkeypatch: pytest.MonkeyPatch) -> None:
    """Step 3 fails without committing, so the saved-check finds no card and the undo runs."""

    def finish(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> bool:
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(card_service, "finish_upload", finish)


def in_card_folder(storage: FakeStorage, prefix: str) -> set[str]:
    return {k for k in storage.objects if k.startswith(prefix + "/")}


def test_an_undo_that_meets_a_saved_card_gives_its_photos_back(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    failing_step_3(monkeypatch)
    real_release = card_service.release_upload
    landed: dict[str, str] = {}

    def release(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> bool:
        landed["prefix"] = land_the_commit(conn, network, person, upload)
        return real_release(tx, upload, prefix)

    monkeypatch.setattr(card_service, "release_upload", release)
    client = client_for(network.admin_claims, storage)

    with pytest.raises(psycopg.OperationalError):
        attach(client, person, upload_id)

    prefix = landed["prefix"]
    assert storage.deleted == []
    assert in_card_folder(storage, prefix) == {f"{prefix}/{side}.jpg" for side in SIDES}
    assert not any("/pending/" in k for k in storage.objects)


def test_an_undo_whose_claim_was_swept_deletes_the_photos_it_put_back(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    failing_step_3(monkeypatch)
    real_release = card_service.release_upload

    def release(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> bool:
        conn.execute("delete from card_upload where id = %s", (upload,))  # the sweep
        return real_release(tx, upload, prefix)

    monkeypatch.setattr(card_service, "release_upload", release)
    client = client_for(network.admin_claims, storage)

    with pytest.raises(psycopg.OperationalError):
        attach(client, person, upload_id)

    assert storage.deleted == [f"{network.network_id}/pending/{upload_id}"]
    assert storage.objects == {}
    assert cards(conn, person) == []


def test_a_discard_that_meets_a_saved_card_deletes_nothing(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The release fails after the lost COMMIT went through: the discard finds the card."""
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    failing_step_3(monkeypatch)
    landed: dict[str, str] = {}

    def release(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> bool:
        landed["prefix"] = land_the_commit(conn, network, person, upload)
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(card_service, "release_upload", release)
    client = client_for(network.admin_claims, storage)

    with pytest.raises(psycopg.OperationalError):
        attach(client, person, upload_id)

    prefix = landed["prefix"]
    assert storage.deleted == []
    assert in_card_folder(storage, prefix) == {f"{prefix}/{side}.jpg" for side in SIDES}
    assert not any("/pending/" in k for k in storage.objects)


def test_a_discard_waits_for_a_commit_still_open_on_the_server(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lost COMMIT has not finished when the discard checks for a card: the check waits for
    it (the row lock), then finds the card and deletes nothing."""
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    failing_step_3(monkeypatch)
    landing = psycopg.connect(DSN)
    landed: dict[str, str] = {}

    def release(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> bool:
        _, card_folder = claim(conn, upload)
        landed["prefix"] = str(card_folder)
        landing.execute(
            "insert into person_card (network_id, person_id, upload_prefix, has_back,"
            " created_by_person_id, card_upload_id) values (%s, %s, %s, true, %s, %s)",
            (network.network_id, person, card_folder, network.admin_person_id, upload),
        )
        landing.execute("delete from card_upload where id = %s", (upload,))
        threading.Timer(0.5, landing.commit).start()  # still open when the discard checks
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(card_service, "release_upload", release)
    client = client_for(network.admin_claims, storage)

    try:
        with pytest.raises(psycopg.OperationalError):
            attach(client, person, upload_id)
    finally:
        landing.close()

    prefix = landed["prefix"]
    assert storage.deleted == []
    assert in_card_folder(storage, prefix) == {f"{prefix}/{side}.jpg" for side in SIDES}


def test_a_discard_that_cannot_check_for_a_card_deletes_nothing(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    failing_step_3(monkeypatch)
    down = {"now": False}
    real_user_tx = db.user_tx

    def release(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> bool:
        down["now"] = True
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    @contextmanager
    def user_tx(claims: dict[str, str]) -> Iterator[psycopg.Connection[Any]]:
        if down["now"]:
            raise psycopg.OperationalError("connection refused")
        with real_user_tx(claims) as tx:
            yield tx

    monkeypatch.setattr(card_service, "release_upload", release)
    monkeypatch.setattr(db, "user_tx", user_tx)
    client = client_for(network.admin_claims, storage)

    with pytest.raises(psycopg.OperationalError):
        attach(client, person, upload_id)

    # The claimed row stays, so the sweep deletes both folders once it expires.
    assert storage.deleted == []
    assert claim(conn, upload_id)[0]
    assert len(storage.objects) == len(SIDES)


def lose_the_answer_after(
    monkeypatch: pytest.MonkeyPatch, name: str, after: Callable[[UUID], None] | None = None
) -> None:
    """The transaction that calls `card_service.<name>` commits, then its answer is lost (once).
    `after` runs between the commit and the error, as another request would."""
    real, real_user_tx = getattr(card_service, name), db.user_tx
    called: dict[str, UUID] = {}

    def wrapped(tx: psycopg.Connection[Any], upload: UUID, prefix: str) -> object:
        called["upload"] = upload
        return real(tx, upload, prefix)

    @contextmanager
    def user_tx(claims: dict[str, str]) -> Iterator[psycopg.Connection[Any]]:
        with real_user_tx(claims) as tx:
            yield tx
        if "upload" in called:
            upload = called.pop("upload")
            monkeypatch.setattr(card_service, name, real)
            if after is not None:
                after(upload)
            raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(card_service, name, wrapped)
    monkeypatch.setattr(db, "user_tx", user_tx)


def test_a_lost_answer_to_the_claim_leaves_the_upload_attachable(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    before = dict(storage.objects)
    lose_the_answer_after(monkeypatch, "claim_upload")
    client = client_for(network.admin_claims, storage)

    with pytest.raises(psycopg.OperationalError):
        attach(client, person, upload_id)

    assert claim(conn, upload_id) == (False, None)
    assert storage.objects == before
    assert attach(client, person, upload_id).status_code == 201


def test_a_lost_answer_to_the_release_keeps_the_upload_for_a_retry(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    before = dict(storage.objects)
    real_finish = card_service.finish_upload
    failing_step_3(monkeypatch)
    lose_the_answer_after(monkeypatch, "release_upload")
    client = client_for(network.admin_claims, storage)

    with pytest.raises(psycopg.OperationalError):
        attach(client, person, upload_id)

    assert storage.deleted == []
    assert storage.objects == before
    assert claim(conn, upload_id) == (False, None)
    monkeypatch.setattr(card_service, "finish_upload", real_finish)
    assert attach(client, person, upload_id).status_code == 201


def test_a_lost_answer_to_the_release_never_touches_a_retrys_claim(
    conn: psycopg.Connection[Any],
    network: NetworkFixture,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = FakeStorage()
    upload_id = pending_upload(conn, network, storage)
    before = dict(storage.objects)
    retry = f"{network.network_id}/{person}/{uuid4()}"

    def a_retry_claims(upload: UUID) -> None:
        conn.execute(
            "update card_upload set claimed_at = now(), card_prefix = %s where id = %s",
            (retry, upload),
        )

    failing_step_3(monkeypatch)
    lose_the_answer_after(monkeypatch, "release_upload", a_retry_claims)
    client = client_for(network.admin_claims, storage)

    with pytest.raises(psycopg.OperationalError):
        attach(client, person, upload_id)

    assert storage.deleted == []
    assert storage.objects == before
    assert claim(conn, upload_id) == (True, retry)


def test_a_release_only_undoes_the_claim_for_its_own_card_folder(
    conn: psycopg.Connection[Any], network: NetworkFixture, person: UUID
) -> None:
    upload_id = pending_upload(conn, network, FakeStorage())
    mine = f"{network.network_id}/{person}/{uuid4()}"
    other = f"{network.network_id}/{person}/{uuid4()}"
    conn.execute(
        "update card_upload set claimed_at = now(), card_prefix = %s where id = %s",
        (other, upload_id),
    )

    assert release_upload(conn, upload_id, mine) is False
    assert claim(conn, upload_id) == (True, other)

    assert release_upload(conn, upload_id, other) is True
    assert claim(conn, upload_id) == (False, None)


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
