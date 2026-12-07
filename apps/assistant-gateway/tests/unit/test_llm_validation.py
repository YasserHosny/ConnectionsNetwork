"""Requests the LLM route refuses before it reserves anything: no database is needed.

`connect` is replaced by a function that fails the test, so a refusal that opened a connection
(or went on to call the provider) would be caught.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fakes import FakeLlm, jpeg_header
from fastapi.testclient import TestClient

from assistant_gateway.main import create_app
from assistant_gateway.pricing import Usage
from assistant_gateway.providers.llm import LlmResult
from assistant_gateway.routes.llm import LlmRequest, map_content

BODY: dict[str, Any] = {
    "use_case": "person_add",
    "end_user_id": "user-1",
    "system": "Be brief.",
    "messages": [{"role": "user", "content": "hello"}],
}


@pytest.fixture
def fake() -> FakeLlm:
    return FakeLlm(LlmResult("x", Usage(1, 1), "end_turn", "claude-haiku-4-5"))


@pytest.fixture
def no_db_client(fake: FakeLlm, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    def _no_connection(*_a: object, **_k: object) -> None:
        raise AssertionError("a refused request must not open a database connection")

    monkeypatch.setattr("assistant_gateway.routes.common.connect", _no_connection)
    with TestClient(create_app(llm=fake, check_migrations=False)) as c:
        yield c


def post(client: TestClient, headers: dict[str, str], **over: object) -> httpx.Response:
    body = {**BODY, **over}
    return client.post(
        "/v1/llm/messages", json={k: v for k, v in body.items() if v is not None}, headers=headers
    )


def test_requires_a_known_key(no_db_client: TestClient, fake: FakeLlm) -> None:
    assert no_db_client.post("/v1/llm/messages", json=BODY).status_code == 401
    r = no_db_client.post("/v1/llm/messages", json=BODY, headers={"Authorization": "Bearer wrong"})
    assert r.json()["code"] == "auth.unauthenticated"
    assert fake.calls == []


def test_unknown_use_case_is_422(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    r = post(no_db_client, auth, use_case="nope")
    assert r.status_code == 422
    assert r.json()["code"] == "unknown_use_case"
    assert fake.calls == []


def test_input_too_large_is_413(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    # `short` allows 50 characters across system, context and messages.
    r = post(
        no_db_client,
        auth,
        use_case="short",
        system="s" * 20,
        context="c" * 20,
        messages=[{"role": "user", "content": "m" * 11}],
    )
    assert r.status_code == 413
    assert r.json()["code"] == "input_too_large"
    assert fake.calls == []


def test_unpriced_model_is_422_on_a_per_request_use_case(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    r = post(no_db_client, auth, use_case="trial", model="gpt-whatever")
    assert r.status_code == 422
    assert r.json()["code"] == "model_not_allowed"
    assert fake.calls == []


def test_per_request_use_case_needs_a_model(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    r = post(no_db_client, auth, use_case="trial")
    assert r.status_code == 422
    assert r.json()["code"] == "model_required"
    assert fake.calls == []


@pytest.mark.parametrize(
    "over",
    [
        {"messages": []},
        {"messages": [{"role": "user", "content": "x"}] * 41},
        {"messages": [{"role": "system", "content": "x"}]},
        {"messages": [{"role": "user", "content": "x" * 20001}]},
        {"end_user_id": ""},
        {"end_user_id": "u" * 129},
        {"end_user_id": "u\x00x"},
        {"end_user_id": "u\nx"},
        {"unexpected": 1},
    ],
    ids=[
        "no_messages",
        "41_messages",
        "bad_role",
        "long_content",
        "empty_user",
        "long_user",
        "nul_user",
        "newline_user",
        "extra_field",
    ],
)
def test_invalid_bodies_are_422(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm, over: dict[str, Any]
) -> None:
    r = post(no_db_client, auth, **over)
    assert r.status_code == 422
    assert r.json()["code"] == "validation.invalid_request"
    assert fake.calls == []


def test_unknown_effort_is_422(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    r = post(no_db_client, auth, use_case="trial", model="claude-sonnet-5-5", effort="huge")
    assert r.status_code == 422
    assert r.json()["code"] == "validation.invalid_request"
    assert fake.calls == []


# --- Image content blocks -------------------------------------------------------------------


def image_block(data: bytes, media_type: str = "image/jpeg") -> dict[str, str]:
    return {"type": "image", "media_type": media_type, "data": base64.b64encode(data).decode()}


def user_with_images(*images: dict[str, str]) -> dict[str, Any]:
    return {"role": "user", "content": [{"type": "text", "text": "read this"}, *images]}


JPEG = jpeg_header(1600, 1000)


def test_images_on_a_use_case_without_max_images_are_422(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    r = post(no_db_client, auth, messages=[user_with_images(image_block(JPEG))])
    assert r.status_code == 422
    assert r.json()["code"] == "images_not_allowed"
    assert fake.calls == []


def test_more_images_than_allowed_are_422(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    three = [image_block(JPEG)] * 3
    r = post(no_db_client, auth, use_case="scan", messages=[user_with_images(*three)])
    assert r.status_code == 422
    assert r.json()["code"] == "images_not_allowed"
    assert fake.calls == []


@pytest.mark.parametrize(
    "messages",
    [
        [
            user_with_images(image_block(JPEG)),
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "and now?"},
        ],
        [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": [image_block(JPEG)]},
        ],
    ],
    ids=["non_last_message", "assistant_message"],
)
def test_images_outside_the_last_user_message_are_422(
    no_db_client: TestClient,
    auth: dict[str, str],
    fake: FakeLlm,
    messages: list[dict[str, Any]],
) -> None:
    r = post(no_db_client, auth, use_case="scan", messages=messages)
    assert r.status_code == 422
    assert r.json()["code"] == "images_not_allowed"
    assert fake.calls == []


def test_an_image_over_max_image_bytes_is_413(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    # `scan` keeps the default 1 500 000 bytes per image, counted after base64 decoding.
    big = JPEG + b"\0" * (1_500_001 - len(JPEG))
    r = post(no_db_client, auth, use_case="scan", messages=[user_with_images(image_block(big))])
    assert r.status_code == 413
    assert r.json()["code"] == "input_too_large"
    assert fake.calls == []


@pytest.mark.parametrize(
    "image",
    [
        image_block(JPEG, "image/png"),  # the bytes are a JPEG
        image_block(b"not an image at all"),
        {"type": "image", "media_type": "image/jpeg", "data": "%%% not base64 %%%"},
    ],
    ids=["mislabelled", "undecodable_header", "bad_base64"],
)
def test_an_unreadable_image_is_415(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm, image: dict[str, str]
) -> None:
    r = post(no_db_client, auth, use_case="scan", messages=[user_with_images(image)])
    assert r.status_code == 415
    assert r.json()["code"] == "unsupported_image"
    assert fake.calls == []


@pytest.mark.parametrize(
    "content",
    [
        [],
        [{"type": "text", "text": ""}],
        [{"type": "text", "text": "x" * 20001}],
        [{"type": "image", "media_type": "image/gif", "data": "R0lG"}],
        [{"type": "video", "data": "x"}],
        [{"type": "text", "text": "x", "extra": 1}],
        [{"type": "text", "text": "x"}] * 11,
    ],
    ids=["empty", "empty_text", "long_text", "gif", "unknown_type", "extra_field", "11_blocks"],
)
def test_invalid_blocks_are_422(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm, content: list[Any]
) -> None:
    r = post(no_db_client, auth, use_case="scan", messages=[{"role": "user", "content": content}])
    assert r.status_code == 422
    assert r.json()["code"] == "validation.invalid_request"
    assert fake.calls == []


def test_only_text_blocks_count_toward_max_input_chars(
    no_db_client: TestClient, auth: dict[str, str], fake: FakeLlm
) -> None:
    # `short` allows 50 characters; text in blocks counts like a plain string.
    content = [{"type": "text", "text": "m" * 30}, {"type": "text", "text": "n" * 30}]
    r = post(no_db_client, auth, use_case="short", messages=[{"role": "user", "content": content}])
    assert r.status_code == 413
    assert r.json()["code"] == "input_too_large"
    assert fake.calls == []


def test_a_plain_string_content_still_parses_and_maps_unchanged() -> None:
    body = LlmRequest.model_validate(BODY)
    assert body.messages[0].content == "hello"
    assert map_content(body.messages) == [{"role": "user", "content": "hello"}]


def test_blocks_map_to_the_provider_shape() -> None:
    data = base64.b64encode(JPEG).decode()
    body = LlmRequest.model_validate(
        {**BODY, "messages": [user_with_images(image_block(JPEG, "image/jpeg"))]}
    )
    assert map_content(body.messages) == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "read this"},
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": data},
                },
            ],
        }
    ]
