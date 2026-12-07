"""The Assistant Gateway client: HTTP only, never an import of the gateway.

One shared httpx.Client (connections are reused), a 45 s timeout (the gateway's own provider
timeout is 30 s) and no retries: a retry could be billed twice. The key goes in the
Authorization header and nowhere else. No exception or log line carries the key or any text of a
gateway response; an outcome is reduced to a status and one of the gateway's own error codes.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Annotated, Any

import httpx
from fastapi import Depends
from pydantic import BaseModel, ValidationError

from connections_api.config import Settings, get_settings
from connections_api.errors import AppError
from connections_api.modules.assistant.schemas import (
    Budget,
    GatewayResult,
    GatewayStatus,
    GatewayTranscript,
)

logger = logging.getLogger(__name__)

# The voice-add use case: status and speech always use it; complete() takes another by name
# (person_scan for a card).
USE_CASE = "person_add"
TIMEOUT_SECONDS = 45.0

_UNAVAILABLE = (503, "assistant_unavailable", "The assistant is unavailable.")
_FAILED = (502, "assistant_failed", "The assistant could not answer.")
_INPUT_TOO_LARGE = (413, "assistant_input_too_large", "The conversation is too long.")
# (gateway status, gateway code) -> (status, code, safe message) returned to the web.
_KNOWN_ERRORS: dict[tuple[int, str], tuple[int, str, str]] = {
    (429, "budget_exhausted"): (
        429,
        "assistant_budget_exhausted",
        "The assistant budget is used up.",
    ),
    (429, "rate_limited"): (
        429,
        "assistant_rate_limited",
        "The assistant is busy. Try again soon.",
    ),
    # Speech: the gateway's own refusals, passed on so the web can say what is wrong.
    (409, "speech_mode_browser"): (
        409,
        "assistant_speech_mode_browser",
        "Speech is set to the browser, not the server.",
    ),
    # The text of a turn (system, context and messages) is over the use case's max_input_chars.
    (413, "input_too_large"): _INPUT_TOO_LARGE,
    (413, "audio_too_large"): (413, "audio_too_large", "The recording is too large."),
    (413, "audio_too_long"): (413, "audio_too_long", "The recording is too long."),
    (415, "unsupported_audio"): (415, "unsupported_audio", "That audio format is not supported."),
    # A card photo the gateway cannot read (the API checks only that it is a JPEG at all).
    (415, "unsupported_image"): (415, "unsupported_image", "That image format is not supported."),
    (502, "provider_bad_output"): _FAILED,
    (502, "provider_truncated"): _FAILED,
    (502, "provider_refused"): _FAILED,
    (502, "provider_unavailable"): _FAILED,
}


class AssistantError(AppError):
    """A failure the web may see: the standard envelope, with the assistant's own code."""

    def __init__(self, status_code: int, code: str, safe_message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.safe_message = safe_message
        super().__init__()


def unavailable() -> AssistantError:
    return AssistantError(*_UNAVAILABLE)


def input_too_large() -> AssistantError:
    return AssistantError(*_INPUT_TOO_LARGE)


def not_configured() -> AssistantError:
    return AssistantError(503, "assistant_not_configured", "The assistant is not set up.")


class _StatusBody(BaseModel):
    class Speech(BaseModel):
        mode: str
        language: str | None = None

    speech: Speech
    available: bool
    budget: Budget


class _LlmBody(BaseModel):
    output: object
    budget: Budget


class _SpeechBody(BaseModel):
    text: str
    budget: Budget


class GatewayClient:
    def __init__(
        self, base_url: str, key: str, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url,
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            headers={"Authorization": f"Bearer {key}"},
        )

    def status(self, end_user_id: str) -> GatewayStatus:
        body = self._send(
            "GET", "/v1/status", params={"use_case": USE_CASE, "end_user_id": end_user_id}
        )
        parsed = self._parse(_StatusBody, body)
        if parsed.speech.mode not in ("browser", "server"):
            raise unavailable()
        return GatewayStatus(
            available=parsed.available,
            speech_mode="server" if parsed.speech.mode == "server" else "browser",
            language=parsed.speech.language,
            budget=parsed.budget,
        )

    def complete(
        self,
        *,
        end_user_id: str,
        system: str,
        context: str | None,
        messages: list[dict[str, Any]],
        output_schema: dict[str, Any],
        use_case: str = USE_CASE,
    ) -> GatewayResult:
        # No model or effort: the gateway's use case config decides both. A message's content
        # is a string, or (the last user message only) a list of text and image blocks.
        payload: dict[str, Any] = {
            "use_case": use_case,
            "end_user_id": end_user_id,
            "system": system,
            "messages": messages,
            "output_schema": output_schema,
        }
        if context:
            payload["context"] = context
        body = self._send("POST", "/v1/llm/messages", json=payload)
        parsed = self._parse(_LlmBody, body)
        return GatewayResult(output=parsed.output, budget=parsed.budget)

    def transcribe(
        self, *, end_user_id: str, audio: bytes, mime: str, language: str | None
    ) -> GatewayTranscript:
        data = {"use_case": USE_CASE, "end_user_id": end_user_id}
        if language:
            data["language"] = language
        body = self._send(
            "POST",
            "/v1/speech/transcribe",
            data=data,
            files={"file": ("audio", audio, mime)},
        )
        parsed = self._parse(_SpeechBody, body)
        return GatewayTranscript(text=parsed.text, budget=parsed.budget)

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> object:
        try:
            response = self._client.request(
                method, path, params=params, json=json, data=data, files=files
            )
        except httpx.HTTPError as exc:
            # The exception's text can name the host or quote the request: class name only,
            # and no chained cause.
            logger.warning("assistant gateway call failed: %s", type(exc).__name__)
            raise unavailable() from None
        if response.is_success:
            try:
                return response.json()
            except ValueError:
                logger.warning("assistant gateway sent a body that is not JSON")
                raise unavailable() from None
        raise self._error_for(response) from None

    @staticmethod
    def _error_for(response: httpx.Response) -> AssistantError:
        status = response.status_code
        if status in (401, 403):
            logger.warning("assistant gateway refused the key", extra={"gateway_status": status})
            return unavailable()
        code = _error_code(response)
        mapped = _KNOWN_ERRORS.get((status, code or ""))
        logger.warning(
            "assistant gateway error",
            extra={"gateway_status": status, "gateway_code": code},
        )
        return AssistantError(*(mapped or _UNAVAILABLE))

    @staticmethod
    def _parse[M: BaseModel](model: type[M], body: object) -> M:
        try:
            return model.model_validate(body)
        except ValidationError:
            # The error text quotes the body; log that it was malformed and nothing else.
            logger.warning("assistant gateway sent an unexpected body")
            raise unavailable() from None


def _error_code(response: httpx.Response) -> str | None:
    """The gateway's own `code`, when the error body has one. The rest of the body is ignored."""
    try:
        body = response.json()
    except ValueError:
        return None
    code = body.get("code") if isinstance(body, dict) else None
    return code if isinstance(code, str) and len(code) <= 64 else None


@lru_cache(maxsize=4)
def _client_for(url: str, key: str) -> GatewayClient:
    return GatewayClient(url, key)


def get_gateway(settings: Annotated[Settings, Depends(get_settings)]) -> GatewayClient | None:
    """The process's gateway client, or None when the assistant is not configured.

    Built once per (url, key), so connections are reused. Tests override this dependency.
    """
    if not settings.assistant_configured:
        return None
    assert settings.assistant_gateway_url is not None
    assert settings.assistant_gateway_key is not None
    return _client_for(
        settings.assistant_gateway_url, settings.assistant_gateway_key.get_secret_value()
    )
