from __future__ import annotations

import pytest
from pydantic import ValidationError

from connections_api.config import Settings

REQUIRED = (
    "API_ENV",
    "API_CORS_ORIGINS",
    "SUPABASE_URL",
    "SUPABASE_ANON_KEY",
    "SUPABASE_JWT_AUDIENCE",
    "SUPABASE_JWT_ISSUER",
    "DATABASE_URL",
    "WEB_PUBLIC_URL",
)


def test_settings_load_from_environment() -> None:
    settings = Settings()

    assert settings.api_env == "local"
    assert settings.api_cors_origins == ("http://localhost:4200",)
    assert settings.web_public_url == "http://localhost:4200"


def test_cors_origins_split_on_commas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_CORS_ORIGINS", "http://a.test, http://b.test ,")

    assert Settings().api_cors_origins == ("http://a.test", "http://b.test")


@pytest.mark.parametrize("name", REQUIRED)
def test_every_required_variable_is_required(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(name)

    with pytest.raises(ValidationError):
        Settings()


def test_validation_errors_never_echo_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_ENV", "not-an-environment")

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "fake-anon-key-for-tests-only" not in str(excinfo.value)
    assert "postgres:postgres" not in str(excinfo.value)


def test_jwt_secret_is_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPABASE_JWT_SECRET")

    assert Settings().supabase_jwt_secret is None


def test_jwt_secret_is_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings()

    assert settings.supabase_jwt_secret is not None
    assert "test-secret-value" not in repr(settings)


def test_assistant_is_off_unless_url_and_key_are_both_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AG_GATEWAY_URL", raising=False)
    monkeypatch.delenv("AG_GATEWAY_KEY", raising=False)
    assert Settings().assistant_configured is False

    monkeypatch.setenv("AG_GATEWAY_URL", "http://127.0.0.1:8100")
    assert Settings().assistant_configured is False

    monkeypatch.setenv("AG_GATEWAY_KEY", "a-key")
    settings = Settings()
    assert settings.assistant_configured is True
    assert settings.assistant_gateway_key is not None
    assert "a-key" not in repr(settings)


def test_api_boots_with_neither_gateway_variable_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AG_GATEWAY_URL", raising=False)
    monkeypatch.delenv("AG_GATEWAY_KEY", raising=False)

    settings = Settings()

    assert settings.assistant_gateway_url is None
    assert settings.assistant_gateway_key is None
    assert settings.assistant_configured is False


@pytest.mark.parametrize("blank", ["", "   "])
@pytest.mark.parametrize("name", ["AG_GATEWAY_URL", "AG_GATEWAY_KEY"])
def test_a_blank_gateway_variable_counts_as_unset(
    name: str, blank: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # docker-compose passes AG_GATEWAY_KEY=${AG_GATEWAY_KEY:-}, so "off" arrives as "".
    monkeypatch.setenv("AG_GATEWAY_URL", "http://127.0.0.1:8100")
    monkeypatch.setenv("AG_GATEWAY_KEY", "a-key")
    monkeypatch.setenv(name, blank)

    settings = Settings()

    assert settings.assistant_configured is False
    if name == "AG_GATEWAY_KEY":
        assert settings.assistant_gateway_key is None
    else:
        assert settings.assistant_gateway_url is None


def test_card_storage_is_off_by_default_and_the_bucket_is_person_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SUPABASE_STORAGE_KEY", raising=False)

    settings = Settings()

    assert settings.supabase_storage_key is None
    assert settings.card_bucket == "person-cards"


def test_the_storage_key_is_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_STORAGE_KEY", "service-role-key-xyz")

    settings = Settings()

    assert settings.supabase_storage_key is not None
    assert "service-role-key-xyz" not in repr(settings)
