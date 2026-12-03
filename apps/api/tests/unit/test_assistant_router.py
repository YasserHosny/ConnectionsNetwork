"""GET /api/v1/assistant/status: admin only, never an error for a gateway problem."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from connections_api.deps import AdminContext, current_admin
from connections_api.main import create_app
from connections_api.modules.assistant.gateway import AssistantError
from connections_api.modules.assistant.router import get_gateway
from connections_api.modules.assistant.schemas import Budget, GatewayStatus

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
