"""GET /api/v1/assistant/status: admin only, never an error for a gateway problem."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from connections_api.deps import AdminContext, current_admin
from connections_api.main import create_app
from connections_api.modules.assistant import router as router_module
from connections_api.modules.assistant.gateway import AssistantError
from connections_api.modules.assistant.prompt import Vocabulary
from connections_api.modules.assistant.router import get_gateway
from connections_api.modules.assistant.schemas import (
    Budget,
    GatewayResult,
    GatewayStatus,
    GatewayTranscript,
)

ADMIN = AdminContext(network_id=uuid4(), person_id=uuid4(), claims={})


class FakeGateway:
    def __init__(self, result: GatewayStatus | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[str] = []

    def status(self, end_user_id: str) -> GatewayStatus:
        self.calls.append(end_user_id)
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def build_client(gateway: object | None, *, admin: bool = True) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_gateway] = lambda: gateway
    if admin:
        app.dependency_overrides[current_admin] = lambda: ADMIN
    yield TestClient(app)


@pytest.fixture
def client_admin() -> Iterator[TestClient]:
    yield from build_client(None)


@pytest.fixture
def fake_gateway() -> FakeGateway:
    return FakeGateway(
        GatewayStatus(
            available=True,
            speech_mode="server",
            language="ar",
            budget=Budget(used_usd=2.5, cap_usd=10.0, warning=True),
        )
    )


@pytest.fixture
def client_fake(fake_gateway: FakeGateway) -> Iterator[TestClient]:
    yield from build_client(fake_gateway)


@pytest.fixture
def client_failing() -> Iterator[TestClient]:
    error = AssistantError(503, "assistant_unavailable", "The assistant is unavailable.")
    yield from build_client(FakeGateway(error=error))


@pytest.fixture
def client_anon() -> Iterator[TestClient]:
    yield from build_client(None, admin=False)


def test_status_not_configured(client_admin: TestClient) -> None:
    r = client_admin.get("/api/v1/assistant/status")

    assert r.status_code == 200
    assert r.json() == {"available": False, "reason": "not_configured"}


def test_status_passes_gateway_mode_and_budget(
    client_fake: TestClient, fake_gateway: FakeGateway
) -> None:
    r = client_fake.get("/api/v1/assistant/status")

    assert r.status_code == 200
    assert r.json() == {
        "available": True,
        "reason": None,
        "speech": {"mode": "server", "language": "ar", "max_seconds": 59},
        "budget": {"used_usd": 2.5, "cap_usd": 10.0, "warning": True},
    }
    assert fake_gateway.calls == [str(ADMIN.person_id)]


def test_status_reports_an_exhausted_budget_as_unavailable_without_a_reason() -> None:
    gateway = FakeGateway(
        GatewayStatus(
            available=False,
            speech_mode="browser",
            language=None,
            budget=Budget(used_usd=10.0, cap_usd=10.0, warning=True),
        )
    )
    (client,) = build_client(gateway)

    body = client.get("/api/v1/assistant/status").json()

    assert body["available"] is False
    assert body["reason"] is None
    assert body["speech"] == {"mode": "browser", "language": None, "max_seconds": 59}


def test_status_gateway_down_is_unavailable_not_500(client_failing: TestClient) -> None:
    r = client_failing.get("/api/v1/assistant/status")

    assert r.status_code == 200
    assert r.json() == {"available": False, "reason": "unavailable"}


def test_status_requires_admin(client_anon: TestClient) -> None:
    r = client_anon.get("/api/v1/assistant/status")

    assert r.status_code == 401


def test_get_gateway_is_none_when_unset_and_reuses_one_client_per_config() -> None:
    from pydantic import SecretStr

    from connections_api.config import get_settings

    base = get_settings()
    unset = base.model_copy(update={"assistant_gateway_url": None, "assistant_gateway_key": None})
    half = base.model_copy(
        update={"assistant_gateway_url": "http://gw.test", "assistant_gateway_key": None}
    )
    both = base.model_copy(
        update={"assistant_gateway_url": "http://gw.test", "assistant_gateway_key": SecretStr("k")}
    )

    assert get_gateway(unset) is None
    assert get_gateway(half) is None
    first = get_gateway(both)
    assert first is not None
    assert get_gateway(both) is first


# --- POST /assistant/person-draft ---------------------------------------------------------------

DRAFT_URL = "/api/v1/assistant/person-draft"
MARKER = "MARKER-91"


class FakeLlm:
    def __init__(self, output: object | None = None, error: Exception | None = None) -> None:
        self.output = output if output is not None else {"changes": {}, "reply": "", "declined": []}
        self.error = error
        self.calls: list[dict[str, object]] = []
        self.tx_open_at_call: list[bool] = []

    def complete(self, **kwargs: object) -> GatewayResult:
        self.calls.append(kwargs)
        self.tx_open_at_call.append(TxProbe.open)
        if self.error is not None:
            raise self.error
        return GatewayResult(
            output=self.output, budget=Budget(used_usd=1.0, cap_usd=10.0, warning=False)
        )


class TxProbe:
    open = False
    claims: list[dict[str, str]] = []


@pytest.fixture(autouse=True)
def fake_db(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def user_tx(claims: dict[str, str]) -> Iterator[object]:
        TxProbe.open = True
        TxProbe.claims.append(claims)
        try:
            yield object()
        finally:
            TxProbe.open = False

    TxProbe.open = False
    TxProbe.claims = []
    monkeypatch.setattr(router_module.db, "user_tx", user_tx)
    monkeypatch.setattr(
        router_module, "load_vocabulary", lambda conn: Vocabulary(skills=[], industries=[])
    )


def post_draft(client: TestClient, **overrides: object) -> httpx.Response:
    body: dict[str, Any] = {"utterance": "ahmed", "form": {}, "history": [], "declined": []}
    return client.post(DRAFT_URL, json={**body, **overrides})


def test_person_draft_returns_changes_reply_and_budget() -> None:
    llm = FakeLlm(
        {
            "changes": {"nameAr": "أحمد", "strength": "strong"},
            "reply": "طيب",
            "declined": ["phone"],
        }
    )
    (client,) = build_client(llm)

    r = post_draft(client, utterance="  ahmed  ")

    assert r.status_code == 200
    assert r.json() == {
        "changes": {"nameAr": "أحمد", "strength": "strong"},
        "reply": "طيب",
        "declined": ["phone"],
        "new_skills": [],
        "budget": {"used_usd": 1.0, "cap_usd": 10.0, "warning": False},
    }
    assert llm.calls[0]["end_user_id"] == str(ADMIN.person_id)
    assert llm.calls[0]["messages"] == [{"role": "user", "content": "ahmed"}]


def test_person_draft_drops_strength_when_connected_to_someone_else() -> None:
    llm = FakeLlm({"changes": {"strength": "strong", "city": "Cairo"}, "reply": "", "declined": []})
    (client,) = build_client(llm)

    r = post_draft(client, form={"connectedToAdmin": False})

    assert r.json()["changes"] == {"city": "Cairo"}


def test_the_database_transaction_is_closed_before_the_gateway_call() -> None:
    llm = FakeLlm()
    (client,) = build_client(llm)

    assert post_draft(client).status_code == 200

    assert llm.tx_open_at_call == [False]
    assert TxProbe.claims == [ADMIN.claims]


@pytest.mark.parametrize(
    "overrides",
    [
        {"form": {"connectTo": "someone"}},
        {"form": {"contacts": "not a list"}},
        {"utterance": "   "},
        {"utterance": "x" * 2001},
        {"history": [{"utterance": "a", "reply": "b"}] * 11},
        {"history": [{"utterance": "a", "reply": "r" * 501}]},
        {"history": [{"utterance": "a" * 2001, "reply": "b"}]},
        {"declined": ["strength"]},
        {"declined": ["name"]},
    ],
)
def test_invalid_request_is_422_and_never_reaches_the_gateway(overrides: dict[str, Any]) -> None:
    llm = FakeLlm()
    (client,) = build_client(llm)

    assert post_draft(client, **overrides).status_code == 422
    assert llm.calls == []


def test_invalid_form_rows_are_dropped_and_the_turn_goes_on() -> None:
    llm = FakeLlm()
    (client,) = build_client(llm)
    form = {
        "nameLatin": "Sara",
        "socialLinks": [
            {"kind": "website", "url": "my site"},
            {"kind": "linkedin", "url": "linkedin.com/in/sara"},
        ],
        "contacts": [{"kind": "phone", "value": ""}, {"kind": "pager", "value": "1"}],
        "skills": [{"label": "", "category": "technical"}, {"label": "Go", "category": "nope"}],
        "industries": ["", "Banking", "x" * 101],
        "availableFor": ["freelance", "space_travel"],
    }

    r = post_draft(client, form=form)

    assert r.status_code == 200
    sent = json.loads(str(llm.calls[0]["context"]))["form"]
    assert sent["socialLinks"] == [{"kind": "linkedin", "url": "https://linkedin.com/in/sara"}]
    assert "my site" not in str(llm.calls[0]["context"])
    assert sent["contacts"] == []
    assert sent["skills"] == []
    assert sent["industries"] == ["Banking"]
    assert sent["availableFor"] == ["freelance"]
    assert sent["nameLatin"] == "Sara"


def test_over_long_form_text_is_still_422_naming_the_field() -> None:
    llm = FakeLlm()
    (client,) = build_client(llm)

    r = post_draft(client, form={"organization": "x" * 201})

    assert r.status_code == 422
    assert [d["loc"] for d in r.json()["details"]] == [["body", "form", "organization"]]
    assert llm.calls == []


def test_a_turn_that_cannot_fit_the_gateway_is_413_and_never_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    huge = Vocabulary(skills=[], industries=[f"industry {i:05d} " + "x" * 80 for i in range(1000)])
    monkeypatch.setattr(router_module, "load_vocabulary", lambda conn: huge)
    llm = FakeLlm()
    (client,) = build_client(llm)

    r = post_draft(client)

    assert r.status_code == 413
    assert r.json()["code"] == "assistant_input_too_large"
    assert llm.calls == []


def test_ten_turns_of_history_and_empty_reply_are_accepted() -> None:
    llm = FakeLlm()
    (client,) = build_client(llm)

    r = post_draft(client, history=[{"utterance": "a", "reply": ""}] * 10, declined=["skills"])

    assert r.status_code == 200
    messages = llm.calls[0]["messages"]
    assert isinstance(messages, list)
    # The gateway refuses an empty message: a blank reply is left out, never sent as "".
    assert len(messages) == 11
    assert [m["role"] for m in messages] == ["user"] * 11
    assert all(m["content"].strip() for m in messages)


def test_not_configured_is_503(client_admin: TestClient) -> None:
    r = post_draft(client_admin)

    assert r.status_code == 503
    assert r.json()["code"] == "assistant_not_configured"
    assert TxProbe.claims == []


def test_requires_admin(client_anon: TestClient) -> None:
    assert post_draft(client_anon).status_code == 401


def test_gateway_failure_passes_its_code_through() -> None:
    error = AssistantError(429, "assistant_budget_exhausted", "The assistant budget is used up.")
    (client,) = build_client(FakeLlm(error=error))

    r = post_draft(client)

    assert r.status_code == 429
    assert r.json()["code"] == "assistant_budget_exhausted"


def test_rate_limited_to_30_a_minute() -> None:
    (client,) = build_client(FakeLlm())

    statuses = [post_draft(client).status_code for _ in range(31)]

    assert statuses[:30] == [200] * 30
    assert statuses[30] == 429


def _plant() -> dict[str, Any]:
    return {
        "utterance": f"{MARKER} utterance",
        "form": {"nameLatin": f"{MARKER} form"},
        "history": [{"utterance": f"{MARKER} history", "reply": f"{MARKER} earlier"}],
    }


def keep_capturing(caplog: pytest.LogCaptureFixture) -> None:
    """create_app() rebuilds the root handlers, which drops pytest's capture handler."""
    logging.getLogger().addHandler(caplog.handler)


def assert_log_line(caplog: pytest.LogCaptureFixture, *, status: int, code: str) -> None:
    records = [r for r in caplog.records if r.name == "connections_api.modules.assistant.router"]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.INFO
    assert (record.__dict__["status"], record.__dict__["code"]) == (status, code)
    assert MARKER not in caplog.text
    for r in caplog.records:
        assert MARKER not in repr(r.__dict__)


def test_one_log_line_with_counts_and_never_text(caplog: pytest.LogCaptureFixture) -> None:
    llm = FakeLlm(
        {
            "changes": {
                "nameLatin": MARKER,
                "bogus": 1,
                "skills": [{"label": f"{MARKER} skill", "category": "technical"}],
            },
            "reply": f"{MARKER} reply",
            "declined": [],
        }
    )
    (client,) = build_client(llm)
    keep_capturing(caplog)

    with caplog.at_level(logging.DEBUG):
        r = post_draft(client, **_plant())

    assert r.status_code == 200
    assert_log_line(caplog, status=200, code="ok")
    record = next(r for r in caplog.records if r.name.endswith("assistant.router"))
    assert record.__dict__["dropped_count"] == 1
    assert record.__dict__["new_skills_count"] == 1


def test_a_failed_call_logs_its_code_and_never_text(caplog: pytest.LogCaptureFixture) -> None:
    error = AssistantError(502, "assistant_failed", f"{MARKER} in a message")
    (client,) = build_client(FakeLlm(error=error))
    keep_capturing(caplog)

    with caplog.at_level(logging.DEBUG):
        r = post_draft(client, **_plant())

    assert r.status_code == 502
    assert_log_line(caplog, status=502, code="assistant_failed")


# --- POST /assistant/transcribe -----------------------------------------------------------------

TRANSCRIBE_URL = "/api/v1/assistant/transcribe"
MAX_AUDIO_BYTES = 10 * 1024 * 1024


class FakeSpeech:
    def __init__(self, text: str = "hello", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[dict[str, object]] = []

    def transcribe(self, **kwargs: object) -> GatewayTranscript:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return GatewayTranscript(
            text=self.text, budget=Budget(used_usd=1.5, cap_usd=10.0, warning=False)
        )


def post_audio(
    client: TestClient,
    audio: bytes = b"audio-bytes",
    content_type: str | None = "audio/webm",
    language: str | None = None,
) -> httpx.Response:
    files = {"file": ("clip", audio, content_type)} if content_type else {"file": ("clip", audio)}
    data = {"language": language} if language else None
    return client.post(TRANSCRIBE_URL, files=files, data=data)


@pytest.fixture
def speech_gateway() -> FakeSpeech:
    return FakeSpeech()


@pytest.fixture
def client_speech(speech_gateway: FakeSpeech) -> Iterator[TestClient]:
    yield from build_client(speech_gateway)


def test_transcribe_forwards_audio_and_returns_text(
    client_speech: TestClient, speech_gateway: FakeSpeech
) -> None:
    r = post_audio(client_speech, b"opus-data", "audio/webm;codecs=opus", language="ar")

    assert r.status_code == 200
    assert r.json() == {
        "text": "hello",
        "budget": {"used_usd": 1.5, "cap_usd": 10.0, "warning": False},
    }
    assert speech_gateway.calls == [
        {
            "end_user_id": str(ADMIN.person_id),
            "audio": b"opus-data",
            "mime": "audio/webm;codecs=opus",
            "language": "ar",
        }
    ]


def test_transcribe_language_is_optional_and_content_type_defaults(
    client_speech: TestClient, speech_gateway: FakeSpeech
) -> None:
    r = post_audio(client_speech, b"x", content_type=None)

    assert r.status_code == 200
    assert speech_gateway.calls[0]["language"] is None
    assert speech_gateway.calls[0]["mime"] == "application/octet-stream"


def test_oversize_upload_is_413_before_gateway(
    client_speech: TestClient, speech_gateway: FakeSpeech
) -> None:
    r = post_audio(client_speech, b"\0" * (MAX_AUDIO_BYTES + 1))

    assert r.status_code == 413
    assert r.json()["code"] == "audio_too_large"
    assert speech_gateway.calls == []


def test_an_upload_of_exactly_10_mb_is_forwarded(
    client_speech: TestClient, speech_gateway: FakeSpeech
) -> None:
    r = post_audio(client_speech, b"\0" * MAX_AUDIO_BYTES)

    assert r.status_code == 200
    assert len(speech_gateway.calls) == 1


def test_empty_upload_is_422_audio_empty(
    client_speech: TestClient, speech_gateway: FakeSpeech
) -> None:
    r = post_audio(client_speech, b"")

    assert r.status_code == 422
    assert r.json()["code"] == "audio_empty"
    assert speech_gateway.calls == []


def test_a_missing_file_is_422(client_speech: TestClient, speech_gateway: FakeSpeech) -> None:
    r = client_speech.post(TRANSCRIBE_URL, data={"language": "ar"})

    assert r.status_code == 422
    assert speech_gateway.calls == []


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (409, "assistant_speech_mode_browser"),
        (413, "audio_too_large"),
        (413, "audio_too_long"),
        (415, "unsupported_audio"),
        (429, "assistant_budget_exhausted"),
        (503, "assistant_unavailable"),
    ],
)
def test_transcribe_gateway_errors_pass_through(status: int, code: str) -> None:
    (client,) = build_client(FakeSpeech(error=AssistantError(status, code, "safe")))

    r = post_audio(client)

    assert r.status_code == status
    assert r.json()["code"] == code


def test_transcribe_not_configured_is_503(client_admin: TestClient) -> None:
    r = post_audio(client_admin)

    assert r.status_code == 503
    assert r.json()["code"] == "assistant_not_configured"


def test_transcribe_requires_admin(client_anon: TestClient) -> None:
    assert post_audio(client_anon).status_code == 401


def test_transcribe_rate_limited_to_20_a_minute() -> None:
    (client,) = build_client(FakeSpeech())

    statuses = [post_audio(client).status_code for _ in range(21)]

    assert statuses[:20] == [200] * 20
    assert statuses[20] == 429


def test_transcribe_logs_one_line_and_never_audio_or_transcript(
    caplog: pytest.LogCaptureFixture,
) -> None:
    (client,) = build_client(FakeSpeech(text=f"{MARKER} transcript"))
    keep_capturing(caplog)

    with caplog.at_level(logging.DEBUG):
        r = post_audio(client, f"{MARKER} audio".encode())

    assert r.status_code == 200
    assert_log_line(caplog, status=200, code="ok")
    record = next(r for r in caplog.records if r.name.endswith("assistant.router"))
    assert record.__dict__["bytes"] == len(f"{MARKER} audio")


def test_a_failed_transcribe_logs_its_code_and_never_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = AssistantError(415, "unsupported_audio", f"{MARKER} in a message")
    (client,) = build_client(FakeSpeech(error=error))
    keep_capturing(caplog)

    with caplog.at_level(logging.DEBUG):
        r = post_audio(client, f"{MARKER} audio".encode())

    assert r.status_code == 415
    assert_log_line(caplog, status=415, code="unsupported_audio")
