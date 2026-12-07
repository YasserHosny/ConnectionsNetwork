"""The assistant routes: status, person-draft, transcribe and card-draft. Admin only."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from connections_api.deps import AdminContext, current_admin
from connections_api.errors import ForbiddenError
from connections_api.main import create_app
from connections_api.modules.assistant import router as router_module
from connections_api.modules.assistant.card_prompt import CARD_SYSTEM_PROMPT
from connections_api.modules.assistant.card_uploads import ExpiredUpload
from connections_api.modules.assistant.gateway import AssistantError
from connections_api.modules.assistant.prompt import Vocabulary
from connections_api.modules.assistant.router import get_gateway, get_storage
from connections_api.modules.assistant.schemas import (
    Budget,
    GatewayResult,
    GatewayStatus,
    GatewayTranscript,
)
from connections_api.shared.logging import redact
from connections_api.shared.storage import StorageError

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


def build_client(
    gateway: object | None, *, admin: bool = True, storage: object | None = None
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_gateway] = lambda: gateway
    app.dependency_overrides[get_storage] = lambda: storage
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
    assert r.json() == {"available": False, "reason": "not_configured", "cards": False}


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
        "cards": False,
    }
    assert fake_gateway.calls == [str(ADMIN.person_id)]


def test_status_offers_cards_only_with_the_gateway_available_and_storage_configured(
    fake_gateway: FakeGateway,
) -> None:
    (with_storage,) = build_client(fake_gateway, storage=object())
    exhausted = FakeGateway(
        GatewayStatus(
            available=False,
            speech_mode="browser",
            language=None,
            budget=Budget(used_usd=10.0, cap_usd=10.0, warning=True),
        )
    )
    (used_up,) = build_client(exhausted, storage=object())
    (no_gateway,) = build_client(None, storage=object())

    assert with_storage.get("/api/v1/assistant/status").json()["cards"] is True
    assert used_up.get("/api/v1/assistant/status").json()["cards"] is False
    assert no_gateway.get("/api/v1/assistant/status").json()["cards"] is False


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
    assert r.json() == {"available": False, "reason": "unavailable", "cards": False}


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


# --- POST /assistant/card-draft -----------------------------------------------------------------

CARD_URL = "/api/v1/assistant/card-draft"
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 16
MAX_IMAGE_BYTES = 1_500_000
MAX_THUMB_BYTES = 200_000


class FakeStorage:
    """The bucket in a dict. `fail_put` / `fail_delete` name operations that raise StorageError."""

    def __init__(self, *, fail_put: bool = False, fail_delete: set[str] | None = None) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.fail_put = fail_put
        self.fail_delete = fail_delete or set()
        self.deleted: list[str] = []

    def put(self, key: str, data: bytes, content_type: str) -> None:
        if self.fail_put:
            raise StorageError("put", "status 500")
        self.objects[key] = (data, content_type)

    def delete_prefix(self, prefix: str) -> None:
        if prefix in self.fail_delete:
            raise StorageError("delete", "status 500")
        self.deleted.append(prefix)
        for key in [k for k in self.objects if k.startswith(prefix + "/")]:
            del self.objects[key]


class FakeUploads:
    """The card_upload rows, kept in memory; patched over the router's SQL helpers."""

    def __init__(self) -> None:
        self.rows: dict[UUID, bool] = {}
        self.created: list[dict[str, object]] = []
        self.expired: list[ExpiredUpload] = []
        self.deleted: list[list[UUID]] = []
        self.tx_open: list[bool] = []

    def create_upload(
        self, conn: object, *, network_id: UUID, created_by: UUID, has_back: bool
    ) -> UUID:
        self.tx_open.append(TxProbe.open)
        upload_id = uuid4()
        self.rows[upload_id] = has_back
        self.created.append(
            {
                "id": upload_id,
                "network_id": network_id,
                "created_by": created_by,
                "has_back": has_back,
            }
        )
        return upload_id

    def expired_uploads(self, conn: object, network_id: UUID) -> list[ExpiredUpload]:
        self.tx_open.append(TxProbe.open)
        assert network_id == ADMIN.network_id
        return list(self.expired)

    def delete_uploads(self, conn: object, ids: list[UUID]) -> None:
        self.tx_open.append(TxProbe.open)
        self.deleted.append(list(ids))
        for upload_id in ids:
            self.rows.pop(upload_id, None)


@pytest.fixture
def uploads(monkeypatch: pytest.MonkeyPatch) -> FakeUploads:
    fake = FakeUploads()
    monkeypatch.setattr(router_module, "create_upload", fake.create_upload)
    monkeypatch.setattr(router_module, "expired_uploads", fake.expired_uploads)
    monkeypatch.setattr(router_module, "delete_uploads", fake.delete_uploads)
    return fake


def build_card_client(
    gateway: object | None, storage: object | None, *, admin: object = ADMIN
) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_gateway] = lambda: gateway
    app.dependency_overrides[get_storage] = lambda: storage
    if isinstance(admin, AdminContext):
        app.dependency_overrides[current_admin] = lambda: admin
    elif isinstance(admin, Exception):
        error = admin

        def refuse() -> AdminContext:
            raise error

        app.dependency_overrides[current_admin] = refuse
    return TestClient(app)


def card_payload(**overrides: object) -> str:
    body: dict[str, Any] = {"form": {}, "history": [], "declined": [], "mode": "add"}
    return json.dumps({**body, **overrides})


def post_card(
    client: TestClient,
    *,
    front: tuple[bytes, str] = (JPEG + b"front", "image/jpeg"),
    back: tuple[bytes, str] | None = (JPEG + b"back", "image/jpeg"),
    thumb: tuple[bytes, str] = (JPEG + b"thumb", "image/jpeg"),
    payload: str | None = None,
) -> httpx.Response:
    files: dict[str, tuple[str, bytes, str]] = {
        "front": ("front.jpg", *front),
        "thumb": ("thumb.jpg", *thumb),
    }
    if back is not None:
        files["back"] = ("back.jpg", *back)
    return client.post(CARD_URL, files=files, data={"payload": payload or card_payload()})


def pending(upload_id: UUID | str) -> str:
    return f"{ADMIN.network_id}/pending/{upload_id}"


def test_card_draft_reads_the_card_through_person_scan_and_keeps_the_photos(
    uploads: FakeUploads,
) -> None:
    llm = FakeLlm({"changes": {"nameLatin": "Sara"}, "reply": "ok", "declined": []})
    storage = FakeStorage()
    client = build_card_client(llm, storage)

    r = post_card(client)

    assert r.status_code == 200
    body = r.json()
    upload_id = UUID(body.pop("card_upload_id"))
    assert body == {
        "changes": {"nameLatin": "Sara", "strength": "just_met"},
        "reply": "ok",
        "declined": [],
        "new_skills": [],
        "budget": {"used_usd": 1.0, "cap_usd": 10.0, "warning": False},
    }
    assert uploads.created == [
        {
            "id": upload_id,
            "network_id": ADMIN.network_id,
            "created_by": ADMIN.person_id,
            "has_back": True,
        }
    ]
    assert storage.objects == {
        f"{pending(upload_id)}/front.jpg": (JPEG + b"front", "image/jpeg"),
        f"{pending(upload_id)}/back.jpg": (JPEG + b"back", "image/jpeg"),
        f"{pending(upload_id)}/thumb.jpg": (JPEG + b"thumb", "image/jpeg"),
    }
    call = llm.calls[0]
    assert call["use_case"] == "person_scan"
    assert call["system"] == CARD_SYSTEM_PROMPT
    assert call["end_user_id"] == str(ADMIN.person_id)
    messages = call["messages"]
    assert isinstance(messages, list)
    blocks = messages[-1]["content"]
    images = [b for b in blocks if b["type"] == "image"]
    assert [base64.b64decode(b["data"]) for b in images] == [JPEG + b"front", JPEG + b"back"]
    assert {b["media_type"] for b in images} == {"image/jpeg"}
    assert "mode: add" in blocks[-1]["text"]


def test_a_card_without_a_back_stores_two_objects_and_sends_one_image(
    uploads: FakeUploads,
) -> None:
    llm = FakeLlm()
    storage = FakeStorage()
    client = build_card_client(llm, storage)

    r = post_card(client, back=None)

    assert r.status_code == 200
    upload_id = r.json()["card_upload_id"]
    assert sorted(storage.objects) == [
        f"{pending(upload_id)}/front.jpg",
        f"{pending(upload_id)}/thumb.jpg",
    ]
    assert uploads.created[0]["has_back"] is False
    messages = llm.calls[0]["messages"]
    assert isinstance(messages, list)
    assert [b["type"] for b in messages[-1]["content"]] == ["image", "text"]


def test_update_mode_drops_a_strength_change(uploads: FakeUploads) -> None:
    llm = FakeLlm({"changes": {"strength": "strong", "city": "Cairo"}, "reply": "", "declined": []})
    client = build_card_client(llm, FakeStorage())

    r = post_card(client, payload=card_payload(mode="update", form={"strength": "weak"}))

    assert r.status_code == 200
    assert r.json()["changes"] == {"city": "Cairo"}
    messages = llm.calls[0]["messages"]
    assert isinstance(messages, list)
    assert "mode: update" in messages[-1]["content"][-1]["text"]


def test_update_mode_keeps_the_admins_notes_and_contacts(uploads: FakeUploads) -> None:
    block = "From the card (2026-12-07):\nNational ID: 123"
    llm = FakeLlm(
        {
            "changes": {
                "adminNotes": block,
                "contacts": [{"kind": "email", "value": "sara@example.com"}],
            },
            "reply": "",
            "declined": [],
        }
    )
    client = build_card_client(llm, FakeStorage())
    form = {"adminNotes": "Old note", "contacts": [{"kind": "phone", "value": "+201000000001"}]}

    r = post_card(client, payload=card_payload(mode="update", form=form))

    assert r.json()["changes"] == {
        "adminNotes": f"Old note\n\n{block}",
        "contacts": [
            {"kind": "phone", "value": "+201000000001"},
            {"kind": "email", "value": "sara@example.com"},
        ],
    }


def test_history_goes_before_the_card(uploads: FakeUploads) -> None:
    llm = FakeLlm()
    client = build_card_client(llm, FakeStorage())

    r = post_card(client, payload=card_payload(history=[{"utterance": "hi", "reply": "who?"}]))

    assert r.status_code == 200
    messages = llm.calls[0]["messages"]
    assert isinstance(messages, list)
    assert messages[:2] == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "who?"},
    ]
    assert len(messages) == 3


@pytest.mark.parametrize(
    "part",
    [
        {"front": (b"GIF89a" + b"\0" * 16, "image/gif")},
        {"front": (b"\x89PNG\r\n\x1a\n" + b"\0" * 16, "image/png")},
        {"front": (b"GIF89a" + b"\0" * 16, "image/jpeg")},  # the type lies: not a JPEG
        {"front": (b"", "image/jpeg")},
        {"back": (b"GIF89a" + b"\0" * 16, "image/gif")},
        {"thumb": (b"RIFF\0\0\0\0WEBPVP8 ", "image/webp")},
    ],
)
def test_anything_but_a_jpeg_is_415_and_nothing_is_stored(
    uploads: FakeUploads, part: dict[str, tuple[bytes, str]]
) -> None:
    llm = FakeLlm()
    storage = FakeStorage()
    client = build_card_client(llm, storage)

    r = post_card(client, **part)  # type: ignore[arg-type]

    assert r.status_code == 415
    assert r.json()["code"] == "unsupported_image"
    assert storage.objects == {}
    assert uploads.created == []
    assert llm.calls == []


@pytest.mark.parametrize(
    "part",
    [
        {"front": (JPEG + b"\0" * (MAX_IMAGE_BYTES - len(JPEG) + 1), "image/jpeg")},
        {"back": (JPEG + b"\0" * (MAX_IMAGE_BYTES - len(JPEG) + 1), "image/jpeg")},
        {"thumb": (JPEG + b"\0" * (MAX_THUMB_BYTES - len(JPEG) + 1), "image/jpeg")},
    ],
)
def test_an_image_over_its_limit_is_413_and_nothing_is_stored(
    uploads: FakeUploads, part: dict[str, tuple[bytes, str]]
) -> None:
    llm = FakeLlm()
    storage = FakeStorage()
    client = build_card_client(llm, storage)

    r = post_card(client, **part)  # type: ignore[arg-type]

    assert r.status_code == 413
    assert r.json()["code"] == "image_too_large"
    assert storage.objects == {}
    assert uploads.created == []
    assert llm.calls == []


def test_images_exactly_at_their_limits_are_accepted(uploads: FakeUploads) -> None:
    llm = FakeLlm()
    client = build_card_client(llm, FakeStorage())
    full = JPEG + b"\0" * (MAX_IMAGE_BYTES - len(JPEG))
    thumb = JPEG + b"\0" * (MAX_THUMB_BYTES - len(JPEG))

    r = post_card(client, front=(full, "image/jpeg"), thumb=(thumb, "image/jpeg"))

    assert r.status_code == 200


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        json.dumps({"form": {}, "history": [], "declined": []}),  # no mode
        card_payload(mode="replace"),
        card_payload(utterance="hello"),  # a card turn has no utterance
        card_payload(form={"organization": "x" * 201}),
        card_payload(declined=["strength"]),
    ],
)
def test_an_invalid_payload_is_422_and_nothing_is_stored(
    uploads: FakeUploads, payload: str
) -> None:
    llm = FakeLlm()
    storage = FakeStorage()
    client = build_card_client(llm, storage)

    r = post_card(client, payload=payload)

    assert r.status_code == 422
    assert r.json()["code"] == "validation.invalid_request"
    assert all(d["loc"][:2] == ["body", "payload"] for d in r.json()["details"])
    assert storage.objects == {} and uploads.created == [] and llm.calls == []


def test_a_missing_front_or_thumb_is_422(uploads: FakeUploads) -> None:
    client = build_card_client(FakeLlm(), FakeStorage())

    r = client.post(
        CARD_URL,
        files={"front": ("front.jpg", JPEG, "image/jpeg")},
        data={"payload": card_payload()},
    )

    assert r.status_code == 422
    assert uploads.created == []


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (429, "assistant_budget_exhausted"),
        (502, "assistant_failed"),
        (503, "assistant_unavailable"),
        (415, "unsupported_image"),
    ],
)
def test_a_gateway_failure_passes_its_code_and_discards_the_upload(
    uploads: FakeUploads, status: int, code: str
) -> None:
    storage = FakeStorage()
    client = build_card_client(FakeLlm(error=AssistantError(status, code, "safe")), storage)

    r = post_card(client)

    assert r.status_code == status
    assert r.json()["code"] == code
    upload_id = uploads.created[0]["id"]
    assert uploads.rows == {}
    assert uploads.deleted == [[upload_id]]
    assert storage.objects == {}
    assert storage.deleted == [pending(upload_id)]


class FailingPendingDelete(FakeStorage):
    """Storage that is up for puts but fails to delete any pending folder."""

    def delete_prefix(self, prefix: str) -> None:
        if "/pending/" in prefix:
            raise StorageError("delete", "status 500")
        super().delete_prefix(prefix)


def test_a_failed_discard_keeps_the_row_so_the_sweep_retries(uploads: FakeUploads) -> None:
    storage = FailingPendingDelete()
    client = build_card_client(FakeLlm(error=AssistantError(502, "assistant_failed", "x")), storage)

    r = post_card(client)

    assert r.status_code == 502
    upload_id = uploads.created[0]["id"]
    # The photos are still in pending/, so the row stays for the 24 h sweep to find them.
    assert f"{pending(upload_id)}/front.jpg" in storage.objects
    assert uploads.deleted == []
    assert upload_id in uploads.rows


def test_a_turn_too_large_for_the_gateway_is_413_and_discards_the_upload(
    uploads: FakeUploads, monkeypatch: pytest.MonkeyPatch
) -> None:
    huge = Vocabulary(skills=[], industries=[f"industry {i:05d} " + "x" * 80 for i in range(1000)])
    monkeypatch.setattr(router_module, "load_vocabulary", lambda conn: huge)
    llm = FakeLlm()
    storage = FakeStorage()
    client = build_card_client(llm, storage)

    r = post_card(client)

    assert r.status_code == 413
    assert r.json()["code"] == "assistant_input_too_large"
    assert llm.calls == []
    assert uploads.rows == {} and storage.objects == {}


def test_a_storage_failure_is_503_and_discards_the_upload(uploads: FakeUploads) -> None:
    llm = FakeLlm()
    client = build_card_client(llm, FakeStorage(fail_put=True))

    r = post_card(client)

    assert r.status_code == 503
    assert r.json()["code"] == "cards_unavailable"
    assert uploads.rows == {}
    assert llm.calls == []


def test_old_pending_uploads_are_cleaned_up(uploads: FakeUploads) -> None:  # Review Focus 2
    old_ok, old_failing = uuid4(), uuid4()
    uploads.rows.update({old_ok: True, old_failing: False})
    uploads.expired = [ExpiredUpload(old_ok, None), ExpiredUpload(old_failing, None)]
    storage = FakeStorage(fail_delete={pending(old_failing)})
    storage.objects[f"{pending(old_ok)}/front.jpg"] = (JPEG, "image/jpeg")
    storage.objects[f"{pending(old_failing)}/front.jpg"] = (JPEG, "image/jpeg")
    client = build_card_client(FakeLlm(), storage)

    r = post_card(client)

    assert r.status_code == 200
    new_id = UUID(r.json()["card_upload_id"])
    assert pending(old_ok) in storage.deleted
    # The objects that could not be deleted keep their row, so the next scan tries again.
    assert uploads.deleted == [[old_ok]]
    assert set(uploads.rows) == {old_failing, new_id}
    assert f"{pending(old_failing)}/front.jpg" in storage.objects
    assert f"{pending(new_id)}/front.jpg" in storage.objects


def test_an_unfinished_saves_card_folder_is_swept_too(uploads: FakeUploads) -> None:
    stuck, failing, foreign = uuid4(), uuid4(), uuid4()
    card = f"{ADMIN.network_id}/{uuid4()}/{uuid4()}"
    failing_card = f"{ADMIN.network_id}/{uuid4()}/{uuid4()}"
    other_network = f"{uuid4()}/{uuid4()}/{uuid4()}"
    uploads.rows.update({stuck: False, failing: False, foreign: False})
    uploads.expired = [
        ExpiredUpload(stuck, card),
        ExpiredUpload(failing, failing_card),
        ExpiredUpload(foreign, other_network),
    ]
    storage = FakeStorage(fail_delete={failing_card})
    for prefix in (card, failing_card, other_network):
        storage.objects[f"{prefix}/front.jpg"] = (JPEG, "image/jpeg")
    client = build_card_client(FakeLlm(), storage)

    assert post_card(client).status_code == 200

    assert card in storage.deleted and pending(stuck) in storage.deleted
    # A card folder that could not be deleted keeps its row for the next scan; a folder outside
    # the admin's network is never deleted.
    assert uploads.deleted == [[stuck, foreign]]
    assert f"{failing_card}/front.jpg" in storage.objects
    assert other_network not in storage.deleted
    assert f"{other_network}/front.jpg" in storage.objects


def test_no_database_transaction_is_open_during_the_gateway_call(uploads: FakeUploads) -> None:
    llm = FakeLlm()
    client = build_card_client(llm, FakeStorage())

    assert post_card(client).status_code == 200

    assert llm.tx_open_at_call == [False]
    assert all(uploads.tx_open)
    assert TxProbe.claims and all(c == ADMIN.claims for c in TxProbe.claims)


def test_card_draft_storage_not_configured_is_503_before_anything(uploads: FakeUploads) -> None:
    llm = FakeLlm()
    client = build_card_client(llm, None)

    r = post_card(client)

    assert r.status_code == 503
    assert r.json()["code"] == "cards_not_configured"
    assert uploads.created == [] and llm.calls == [] and TxProbe.claims == []


def test_card_draft_gateway_not_configured_is_503(uploads: FakeUploads) -> None:
    storage = FakeStorage()
    client = build_card_client(None, storage)

    r = post_card(client)

    assert r.status_code == 503
    assert r.json()["code"] == "assistant_not_configured"
    assert uploads.created == [] and storage.objects == {}


def test_card_draft_is_403_for_a_non_admin(uploads: FakeUploads) -> None:
    storage = FakeStorage()
    client = build_card_client(FakeLlm(), storage, admin=ForbiddenError())

    r = post_card(client)

    assert r.status_code == 403
    assert uploads.created == [] and storage.objects == {}


def test_card_draft_is_401_without_a_token(uploads: FakeUploads) -> None:
    client = build_card_client(FakeLlm(), FakeStorage(), admin=None)

    assert post_card(client).status_code == 401


def test_card_draft_rate_limited_to_10_a_minute(uploads: FakeUploads) -> None:
    client = build_card_client(FakeLlm(), FakeStorage())

    statuses = [post_card(client).status_code for _ in range(11)]

    assert statuses[:10] == [200] * 10
    assert statuses[10] == 429


def test_card_draft_logs_one_line_with_ids_and_sizes_never_text_or_images(
    uploads: FakeUploads, caplog: pytest.LogCaptureFixture
) -> None:
    llm = FakeLlm(
        {"changes": {"nameLatin": f"{MARKER} name"}, "reply": f"{MARKER} reply", "declined": []}
    )
    client = build_card_client(llm, FakeStorage())
    keep_capturing(caplog)
    front = JPEG + MARKER.encode()

    with caplog.at_level(logging.DEBUG):
        r = post_card(
            client,
            front=(front, "image/jpeg"),
            payload=card_payload(form={"adminNotes": f"{MARKER} notes"}),
        )

    assert r.status_code == 200
    assert_log_line(caplog, status=200, code="ok")
    record = next(r for r in caplog.records if r.name.endswith("assistant.router"))
    # Redaction masks a run of 8+ digits, which a random UUID sometimes has.
    assert record.__dict__["card_upload_id"] == redact(r.json()["card_upload_id"])
    assert record.__dict__["mode"] == "add"
    assert record.__dict__["front_bytes"] == len(front)
    assert record.__dict__["back_bytes"] == len(JPEG + b"back")
    assert record.__dict__["thumb_bytes"] == len(JPEG + b"thumb")
    assert base64.b64encode(front).decode() not in caplog.text


def test_a_failed_card_draft_logs_its_code_and_never_text(
    uploads: FakeUploads, caplog: pytest.LogCaptureFixture
) -> None:
    error = AssistantError(502, "assistant_failed", f"{MARKER} in a message")
    client = build_card_client(FakeLlm(error=error), FakeStorage())
    keep_capturing(caplog)

    with caplog.at_level(logging.DEBUG):
        r = post_card(client, payload=card_payload(form={"adminNotes": f"{MARKER} notes"}))

    assert r.status_code == 502
    assert_log_line(caplog, status=502, code="assistant_failed")


def test_the_card_date_is_today_in_cairo_not_utc() -> None:
    from datetime import UTC, date, datetime

    # 22:30 UTC on 7 December is 00:30 on 8 December in Cairo (UTC+2).
    assert router_module._today(datetime(2026, 12, 7, 22, 30, tzinfo=UTC)) == date(2026, 12, 8)
    # Midday: the same day either way.
    assert router_module._today(datetime(2026, 12, 7, 10, 0, tzinfo=UTC)) == date(2026, 12, 7)
