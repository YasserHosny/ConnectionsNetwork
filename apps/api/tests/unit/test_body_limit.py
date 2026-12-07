"""BodySizeLimit: a body over the cap is refused before the app (or FastAPI's form parser) runs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator

import httpx
import pytest
from starlette.types import Message, Receive, Scope, Send

from connections_api.shared.body_limit import (
    CARD_DRAFT_BODY_LIMIT,
    CARD_DRAFT_PATH,
    TRANSCRIBE_BODY_LIMIT,
    TRANSCRIBE_PATH,
    BodySizeLimit,
    MiB,
)

LIMIT = 100


class RecordingApp:
    """Reads the whole body, answers 200, and notes that it ran."""

    def __init__(self) -> None:
        self.ran = False
        self.read = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.ran = True
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            self.read += len(message.get("body", b""))
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def call(
    app: RecordingApp, *, chunks: list[bytes], content_length: int | None, path: str = "/up"
) -> tuple[int, bytes]:
    return asyncio.run(_call(app, path=path, chunks=chunks, content_length=content_length))


async def _call(
    app: RecordingApp,
    *,
    path: str = "/up",
    chunks: list[bytes],
    content_length: int | None,
) -> tuple[int, bytes]:
    headers = [] if content_length is None else [(b"content-length", str(content_length).encode())]
    scope: Scope = {"type": "http", "method": "POST", "path": path, "headers": headers}
    queue: list[Message] = [
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ]
    sent: list[Message] = []

    async def receive() -> Message:
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    await BodySizeLimit(app, limits={"/up": LIMIT})(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body


def test_a_declared_length_over_the_cap_is_413_and_the_app_never_runs() -> None:
    app = RecordingApp()

    status, body = call(app, chunks=[b"x" * 10], content_length=LIMIT + 1)

    assert status == 413
    assert json.loads(body)["code"] == "request_too_large"
    assert set(json.loads(body)) == {"code", "message", "details", "trace_id"}
    assert app.ran is False


def test_a_body_without_a_length_is_counted_and_cut_off_at_the_cap() -> None:
    app = RecordingApp()
    chunks = [b"x" * 60, b"x" * 60, b"x" * 60]

    status, body = call(app, chunks=chunks, content_length=None)

    assert status == 413
    assert json.loads(body)["code"] == "request_too_large"
    assert app.read == 60  # the chunk that passed the cap never reached the app


def test_a_body_exactly_at_the_cap_passes() -> None:
    app = RecordingApp()

    status, _ = call(app, chunks=[b"x" * 50, b"x" * 50], content_length=LIMIT)

    assert status == 200
    assert app.read == LIMIT


def test_a_lying_content_length_is_still_counted() -> None:
    app = RecordingApp()

    status, _ = call(app, chunks=[b"x" * 60, b"x" * 60], content_length=10)

    assert status == 413


def test_other_paths_and_other_scopes_are_not_capped() -> None:
    app = RecordingApp()

    status, _ = call(app, path="/other", chunks=[b"x" * 500], content_length=500)

    assert status == 200


# --- through the real app --------------------------------------------------------------------


@pytest.fixture
def anon_client() -> Iterator[httpx.Client]:
    from fastapi.testclient import TestClient

    from connections_api.main import create_app
    from connections_api.modules.assistant.router import get_gateway, get_storage

    app = create_app()
    app.dependency_overrides[get_gateway] = lambda: None
    app.dependency_overrides[get_storage] = lambda: None
    yield TestClient(app)


def test_the_cap_is_the_nginx_cap_for_the_upload_path() -> None:
    assert TRANSCRIBE_BODY_LIMIT == 11 * MiB
    assert TRANSCRIBE_PATH == "/api/v1/assistant/transcribe"


def test_an_oversize_unauthenticated_upload_is_413_not_spooled(anon_client: httpx.Client) -> None:
    r = anon_client.post(
        TRANSCRIBE_PATH, files={"file": ("clip", b"\0" * (TRANSCRIBE_BODY_LIMIT + 1), "audio/webm")}
    )

    assert r.status_code == 413
    assert r.json()["code"] == "request_too_large"
    assert r.headers["cache-control"] == "no-store"


def test_a_chunked_oversize_upload_is_413(anon_client: httpx.Client) -> None:
    def body() -> Iterator[bytes]:
        for _ in range(12):
            yield b"\0" * MiB

    r = anon_client.post(
        TRANSCRIBE_PATH, content=body(), headers={"content-type": "multipart/form-data; boundary=x"}
    )

    assert r.status_code == 413
    assert r.json()["code"] == "request_too_large"


def test_a_normal_upload_still_reaches_the_route(anon_client: httpx.Client) -> None:
    r = anon_client.post(TRANSCRIBE_PATH, files={"file": ("clip", b"audio", "audio/webm")})

    assert r.status_code == 401  # past the cap, refused by the admin check as before


def test_the_card_draft_cap_is_the_nginx_cap_for_its_path() -> None:
    assert CARD_DRAFT_BODY_LIMIT == 4 * MiB
    assert CARD_DRAFT_PATH == "/api/v1/assistant/card-draft"


def test_an_oversize_unauthenticated_card_upload_is_413_not_spooled(
    anon_client: httpx.Client,
) -> None:
    r = anon_client.post(
        CARD_DRAFT_PATH,
        files={"front": ("front.jpg", b"\0" * (CARD_DRAFT_BODY_LIMIT + 1), "image/jpeg")},
        data={"payload": "{}"},
    )

    assert r.status_code == 413
    assert r.json()["code"] == "request_too_large"


def test_a_chunked_oversize_card_upload_is_413(anon_client: httpx.Client) -> None:
    def body() -> Iterator[bytes]:
        for _ in range(5):
            yield b"\0" * MiB

    r = anon_client.post(
        CARD_DRAFT_PATH, content=body(), headers={"content-type": "multipart/form-data; boundary=x"}
    )

    assert r.status_code == 413


def test_a_card_upload_of_two_full_photos_reaches_the_route(anon_client: httpx.Client) -> None:
    photo = b"\0" * 1_500_000
    r = anon_client.post(
        CARD_DRAFT_PATH,
        files={
            "front": ("front.jpg", photo, "image/jpeg"),
            "back": ("back.jpg", photo, "image/jpeg"),
            "thumb": ("thumb.jpg", b"\0" * 200_000, "image/jpeg"),
        },
        data={"payload": "{}"},
    )

    assert r.status_code == 401  # under the cap, refused by the admin check
