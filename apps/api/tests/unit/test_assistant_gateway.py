"""The Assistant Gateway client: the request it sends and how every failure is mapped.

The gateway is never called: an httpx.MockTransport stands in for it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from connections_api.errors import AppError
from connections_api.modules.assistant.gateway import AssistantError, GatewayClient

KEY = "k-raw-gateway-key-123"
BUDGET = {"used_usd": 1.25, "cap_usd": 10.0, "warning": False}


def client_for(handler: Callable[[httpx.Request], httpx.Response], key: str = KEY) -> GatewayClient:
    return GatewayClient("http://gateway.test", key, transport=httpx.MockTransport(handler))


def json_response(status: int, body: object) -> httpx.Response:
    return httpx.Response(status, json=body)


def test_complete_sends_person_add_and_bearer_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return json_response(200, {"output": {"changes": {}}, "model": "m", "budget": BUDGET})

    result = client_for(handler, key="k").complete(
        end_user_id="person-1",
        system="sys",
        context="ctx",
        messages=[{"role": "user", "content": "hi"}],
        output_schema={"type": "object"},
    )

    (req,) = seen
    body = json.loads(req.content)
    assert req.method == "POST"
    assert req.url.path == "/v1/llm/messages"
    assert req.headers["authorization"] == "Bearer k"
    assert body["use_case"] == "person_add"
    assert body["end_user_id"] == "person-1"
    assert body["system"] == "sys"
    assert body["context"] == "ctx"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["output_schema"] == {"type": "object"}
    assert "model" not in body
    assert "effort" not in body
    assert result.output == {"changes": {}}
    assert result.budget.used_usd == 1.25
    assert result.budget.cap_usd == 10.0
    assert result.budget.warning is False


def test_complete_sends_the_given_use_case_and_content_blocks() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return json_response(200, {"output": {"changes": {}}, "model": "m", "budget": BUDGET})

    blocks = [
        {"type": "image", "media_type": "image/jpeg", "data": "AAAA"},
        {"type": "text", "text": "mode: add"},
    ]
    client_for(handler).complete(
        end_user_id="person-1",
        system="sys",
        context=None,
        messages=[{"role": "user", "content": blocks}],
        output_schema={"type": "object"},
        use_case="person_scan",
    )

    (req,) = seen
    body = json.loads(req.content)
    assert body["use_case"] == "person_scan"
    assert body["messages"] == [{"role": "user", "content": blocks}]
    assert "context" not in body


def test_status_and_transcribe_stay_on_person_add() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/status":
            return json_response(
                200,
                {
                    "speech": {"mode": "browser", "language": None},
                    "available": True,
                    "budget": {**BUDGET, "exhausted": False},
                },
            )
        return json_response(200, {"text": "t", "budget": BUDGET})

    gateway = client_for(handler)
    gateway.status("person-1")
    gateway.transcribe(end_user_id="person-1", audio=b"a", mime="audio/webm", language=None)

    status_req, speech_req = seen
    assert status_req.url.params["use_case"] == "person_add"
    assert b'name="use_case"\r\n\r\nperson_add' in speech_req.content


def test_status_reads_mode_language_availability_and_budget() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return json_response(
            200,
            {
                "speech": {"mode": "server", "language": "ar"},
                "available": True,
                "budget": {**BUDGET, "exhausted": False},
            },
        )

    result = client_for(handler).status("person-1")

    (req,) = seen
    assert req.method == "GET"
    assert req.url.path == "/v1/status"
    assert req.url.params["use_case"] == "person_add"
    assert req.url.params["end_user_id"] == "person-1"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert result.available is True
    assert result.speech_mode == "server"
    assert result.language == "ar"
    assert result.budget.cap_usd == 10.0


def test_transcribe_posts_multipart_audio() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return json_response(
            200,
            {
                "text": "hello there",
                "duration_seconds": 2.0,
                "provider": "p",
                "cost_usd": 0.001,
                "budget": BUDGET,
            },
        )

    result = client_for(handler).transcribe(
        end_user_id="person-1", audio=b"AUDIOBYTES", mime="audio/webm", language="ar"
    )

    (req,) = seen
    assert req.url.path == "/v1/speech/transcribe"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert req.headers["content-type"].startswith("multipart/form-data")
    assert b"AUDIOBYTES" in req.content
    assert b'name="use_case"' in req.content and b"person_add" in req.content
    assert b'name="end_user_id"' in req.content and b"person-1" in req.content
    assert b'name="language"' in req.content
    assert b"audio/webm" in req.content
    assert result.text == "hello there"
    assert result.budget.used_usd == 1.25


def test_transcribe_without_language_omits_the_field() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return json_response(200, {"text": "x", "budget": BUDGET})

    client_for(handler).transcribe(end_user_id="p", audio=b"a", mime="audio/webm", language=None)

    assert b'name="language"' not in seen[0].content


COMPLETE_KWARGS: dict[str, Any] = {
    "end_user_id": "p",
    "system": "s",
    "context": None,
    "messages": [{"role": "user", "content": "x"}],
    "output_schema": {},
}


@pytest.mark.parametrize(
    ("status", "code", "expected_status", "expected"),
    [
        (429, "budget_exhausted", 429, "assistant_budget_exhausted"),
        (429, "rate_limited", 429, "assistant_rate_limited"),
        (502, "provider_truncated", 502, "assistant_failed"),
        (502, "provider_bad_output", 502, "assistant_failed"),
        (502, "provider_refused", 502, "assistant_failed"),
        (502, "provider_unavailable", 502, "assistant_failed"),
        (500, "internal_error", 503, "assistant_unavailable"),
        (503, "whatever", 503, "assistant_unavailable"),
        (409, "speech_mode_browser", 409, "assistant_speech_mode_browser"),
        (413, "audio_too_large", 413, "audio_too_large"),
        (413, "audio_too_long", 413, "audio_too_long"),
        (413, "input_too_large", 413, "assistant_input_too_large"),
        (415, "unsupported_audio", 415, "unsupported_audio"),
        (415, "unsupported_image", 415, "unsupported_image"),
        (502, "something_new", 503, "assistant_unavailable"),
        (409, "something_new", 503, "assistant_unavailable"),
        (429, "something_new", 503, "assistant_unavailable"),
    ],
)
def test_gateway_errors_map(status: int, code: str, expected_status: int, expected: str) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return json_response(
            status, {"code": code, "message": "m", "details": None, "trace_id": "t"}
        )

    with pytest.raises(AssistantError) as excinfo:
        client_for(handler).complete(**COMPLETE_KWARGS)

    assert excinfo.value.status_code == expected_status
    assert excinfo.value.code == expected
    assert isinstance(excinfo.value, AppError)


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_is_a_logged_configuration_problem(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return json_response(status, {"code": "auth.unauthenticated", "message": "m"})

    with caplog.at_level(logging.DEBUG), pytest.raises(AssistantError) as excinfo:
        client_for(handler).status("p")

    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "assistant_unavailable"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("assistant gateway refused the key" in r.getMessage() for r in warnings)
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectTimeout("slow"),
        httpx.ConnectError("refused"),
        httpx.RemoteProtocolError("broken"),
    ],
)
def test_timeout_and_connect_error_are_unavailable(exc: Exception) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise exc

    with pytest.raises(AssistantError) as excinfo:
        client_for(handler).complete(**COMPLETE_KWARGS)

    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "assistant_unavailable"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(200, json=["a list"]),
    ],
)
def test_a_malformed_success_body_is_unavailable(response: httpx.Response) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return response

    with pytest.raises(AssistantError) as excinfo:
        client_for(handler).complete(**COMPLETE_KWARGS)

    assert excinfo.value.code == "assistant_unavailable"


def test_a_non_json_error_body_is_still_mapped() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>bad gateway</html>")

    with pytest.raises(AssistantError) as excinfo:
        client_for(handler).complete(**COMPLETE_KWARGS)

    assert excinfo.value.code == "assistant_unavailable"


def test_key_and_body_text_never_in_error_or_log(caplog: pytest.LogCaptureFixture) -> None:
    secret_text = "SECRET-BODY-TEXT-utterance"

    def handler(request: httpx.Request) -> httpx.Response:
        status = 502 if request.url.path.endswith("messages") else 401
        return json_response(
            status,
            {"code": "provider_bad_output", "message": secret_text, "details": {"echo": KEY}},
        )

    gateway = client_for(handler)
    caught: list[AssistantError] = []
    with caplog.at_level(logging.DEBUG):
        for call in (
            lambda: gateway.complete(**COMPLETE_KWARGS),
            lambda: gateway.status("p"),
        ):
            with pytest.raises(AssistantError) as excinfo:
                call()
            caught.append(excinfo.value)

    for error in caught:
        text = f"{error!s} {error!r} {error.details} {error.safe_message} {error.__cause__!r}"
        assert KEY not in text
        assert secret_text not in text
    assert KEY not in caplog.text
    assert secret_text not in caplog.text
    assert "Bearer" not in caplog.text


def test_transport_error_text_is_not_chained_into_the_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach with {KEY}")

    with pytest.raises(AssistantError) as excinfo:
        client_for(handler).status("p")

    assert KEY not in repr(excinfo.value)
    assert excinfo.value.__cause__ is None
