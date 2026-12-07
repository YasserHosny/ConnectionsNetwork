"""The card storage client: the requests it sends and how failures surface.

Supabase Storage is never called: an httpx.MockTransport stands in for it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import httpx
import pytest

from connections_api.config import Settings
from connections_api.shared.storage import CardStorage, StorageError, get_storage

KEY = "sk-service-role-key-123"
BASE = "http://supabase.test"
BUCKET = "person-cards"
OBJECT = "net-1/person-1/card-1/front.jpg"


def storage_for(handler: Callable[[httpx.Request], httpx.Response]) -> CardStorage:
    return CardStorage(BASE, KEY, BUCKET, transport=httpx.MockTransport(handler))


def test_put_posts_the_bytes_with_content_type_and_upsert() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"Key": f"{BUCKET}/{OBJECT}"})

    storage_for(handler).put(OBJECT, b"\xff\xd8jpeg", "image/jpeg")

    (request,) = seen
    assert request.method == "POST"
    assert request.url == f"{BASE}/storage/v1/object/{BUCKET}/{OBJECT}"
    assert request.content == b"\xff\xd8jpeg"
    assert request.headers["content-type"] == "image/jpeg"
    assert request.headers["x-upsert"] == "true"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["apikey"] == KEY


def test_get_returns_the_bytes() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"jpeg-bytes")

    assert storage_for(handler).get(OBJECT) == b"jpeg-bytes"

    (request,) = seen
    assert request.method == "GET"
    assert request.url == f"{BASE}/storage/v1/object/authenticated/{BUCKET}/{OBJECT}"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["apikey"] == KEY


def test_get_is_none_on_404() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"statusCode": "404", "error": "not_found"})

    assert storage_for(handler).get(OBJECT) is None


def test_get_is_none_when_storage_reports_not_found_as_a_400() -> None:
    # Older Storage releases answer a missing object with 400 and statusCode "404" in the body.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"statusCode": "404", "error": "not_found"})

    assert storage_for(handler).get(OBJECT) is None


def test_move_posts_bucket_source_and_destination() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"message": "Successfully moved"})

    storage_for(handler).move("net-1/pending/u-1/front.jpg", OBJECT)

    (request,) = seen
    assert request.method == "POST"
    assert request.url == f"{BASE}/storage/v1/object/move"
    assert json.loads(request.content) == {
        "bucketId": BUCKET,
        "sourceKey": "net-1/pending/u-1/front.jpg",
        "destinationKey": OBJECT,
    }
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["apikey"] == KEY


@pytest.mark.parametrize("status", [404, 400])
def test_move_with_missing_ok_is_false_when_the_source_is_missing(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"statusCode": "404", "error": "not_found"})

    storage = storage_for(handler)

    assert storage.move("net-1/pending/u-1/front.jpg", OBJECT, missing_ok=True) is False
    with pytest.raises(StorageError):
        storage.move("net-1/pending/u-1/front.jpg", OBJECT)


def test_move_is_true_when_it_moved() -> None:
    storage = storage_for(lambda request: httpx.Response(200, json={"message": "ok"}))

    assert storage.move("net-1/pending/u-1/front.jpg", OBJECT, missing_ok=True) is True


def test_delete_prefix_lists_then_deletes_the_full_keys() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith(f"/object/list/{BUCKET}"):
            return httpx.Response(
                200,
                json=[
                    {"name": "front.jpg", "id": "a"},
                    {"name": "back.jpg", "id": "b"},
                    {"name": "thumb.jpg", "id": "c"},
                ],
            )
        return httpx.Response(200, json=[])

    storage_for(handler).delete_prefix("net-1/person-1/card-1/")

    listing, deletion = seen
    assert listing.method == "POST"
    assert listing.url == f"{BASE}/storage/v1/object/list/{BUCKET}"
    body = json.loads(listing.content)
    assert body["prefix"] == "net-1/person-1/card-1"
    assert body["offset"] == 0
    assert deletion.method == "DELETE"
    assert deletion.url == f"{BASE}/storage/v1/object/{BUCKET}"
    assert json.loads(deletion.content) == {
        "prefixes": [
            "net-1/person-1/card-1/front.jpg",
            "net-1/person-1/card-1/back.jpg",
            "net-1/person-1/card-1/thumb.jpg",
        ]
    }
    for request in seen:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert request.headers["apikey"] == KEY


def test_delete_prefix_walks_subfolders_and_pages() -> None:
    pages = {
        ("net-1/person-1", 0): [
            {"name": "card-1", "id": None},
            {"name": "card-2", "id": None},
        ],
        ("net-1/person-1/card-1", 0): [{"name": "front.jpg", "id": "a"}],
        ("net-1/person-1/card-2", 0): [{"name": "front.jpg", "id": "b"}],
    }
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.method == "DELETE":
            deleted.extend(body["prefixes"])
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=pages.get((body["prefix"], body["offset"]), []))

    storage_for(handler).delete_prefix("net-1/person-1")

    assert sorted(deleted) == [
        "net-1/person-1/card-1/front.jpg",
        "net-1/person-1/card-2/front.jpg",
    ]


def test_delete_prefix_with_nothing_under_it_deletes_nothing() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    storage_for(handler).delete_prefix("net-1/person-1/card-1")

    assert [r.method for r in seen] == ["POST"]


@pytest.mark.parametrize("call", ["put", "get", "move", "delete_prefix"])
def test_a_failure_raises_a_storage_error_that_never_carries_the_key(
    call: str, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # Echo the credentials back, as a misbehaving proxy might.
        return httpx.Response(500, json={"message": f"boom {KEY}", "url": str(request.url)})

    storage = storage_for(handler)
    calls: dict[str, Callable[[], object]] = {
        "put": lambda: storage.put(OBJECT, b"x", "image/jpeg"),
        "get": lambda: storage.get(OBJECT),
        "move": lambda: storage.move(OBJECT, "net-1/x.jpg"),
        "delete_prefix": lambda: storage.delete_prefix("net-1/person-1"),
    }

    with caplog.at_level(logging.DEBUG), pytest.raises(StorageError) as excinfo:
        calls[call]()

    assert KEY not in str(excinfo.value)
    assert KEY not in repr(excinfo.value)
    assert KEY not in caplog.text
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__


def test_a_transport_failure_is_a_storage_error_without_the_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.headers['authorization']}")

    with pytest.raises(StorageError) as excinfo:
        storage_for(handler).get(OBJECT)

    assert KEY not in str(excinfo.value)
    assert excinfo.value.__cause__ is None


def test_the_timeout_is_twenty_seconds() -> None:
    storage = CardStorage(BASE, KEY, BUCKET)
    assert storage._client.timeout == httpx.Timeout(20.0)


def test_get_storage_is_none_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPABASE_STORAGE_KEY", raising=False)

    assert get_storage(Settings()) is None


def test_get_storage_is_none_for_a_blank_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_STORAGE_KEY", "  ")

    assert get_storage(Settings()) is None


def test_get_storage_uses_the_configured_url_key_and_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPABASE_STORAGE_KEY", KEY)
    monkeypatch.setenv("CARD_BUCKET", "other-bucket")

    storage = get_storage(Settings())

    assert isinstance(storage, CardStorage)
    assert storage._bucket == "other-bucket"
    assert storage._client.headers["authorization"] == f"Bearer {KEY}"
    assert "storage/v1" in str(storage._client.base_url)


def test_delete_prefix_pages_through_a_full_page_and_chunks_the_delete() -> None:
    first = [{"name": f"f{i:03}.jpg", "id": f"id{i}"} for i in range(100)]
    second = [{"name": f"g{i:03}.jpg", "id": f"gid{i}"} for i in range(7)]
    pages = {0: first, 100: second}
    offsets: list[int] = []
    delete_sizes: list[int] = []
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.method == "DELETE":
            delete_sizes.append(len(body["prefixes"]))
            deleted.extend(body["prefixes"])
            return httpx.Response(200, json=[])
        offsets.append(body["offset"])
        return httpx.Response(200, json=pages.get(body["offset"], []))

    storage_for(handler).delete_prefix("net-1/pending/u-1")

    assert offsets == [0, 100]
    assert delete_sizes == [100, 7]
    assert len(deleted) == 107
    assert deleted[0] == "net-1/pending/u-1/f000.jpg"
    assert deleted[-1] == "net-1/pending/u-1/g006.jpg"


BAD_KEYS = [
    "",
    "/abs/x.jpg",
    "net//x.jpg",
    "net/x.jpg/",
    "net/./x.jpg",
    "net/../x.jpg",
    "net/../../../rest/v1/people",
    "..",
    ".",
]


def no_request(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"a request was sent: {request.url}")


@pytest.mark.parametrize("bad", BAD_KEYS)
def test_a_bad_object_key_is_refused_before_any_request(bad: str) -> None:
    storage = storage_for(no_request)

    with pytest.raises(StorageError):
        storage.put(bad, b"x", "image/jpeg")
    with pytest.raises(StorageError):
        storage.get(bad)
    with pytest.raises(StorageError):
        storage.move(bad, OBJECT)
    with pytest.raises(StorageError):
        storage.move(OBJECT, bad)


@pytest.mark.parametrize(
    "bad",
    ["", "/", "//", "/net-1", "net//p", "net/../p", "net/./p", "..", "net/p%", "net/p_1", "net/%"],
)
def test_a_bad_delete_prefix_is_refused_before_any_request(bad: str) -> None:
    with pytest.raises(StorageError):
        storage_for(no_request).delete_prefix(bad)


def test_a_trailing_slash_on_a_delete_prefix_is_fine() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    storage_for(handler).delete_prefix("net-1/person-1/")

    assert json.loads(seen[0].content)["prefix"] == "net-1/person-1"
