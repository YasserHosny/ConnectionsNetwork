"""A small HTTP client for the Assistant Gateway's trial calls (spec 6.2). HTTP only: it never
imports the gateway.

- `POST /v1/llm/messages` (JSON) -> `{output, model, usage, cost_usd, budget}` (the client keeps
  `usage.output_tokens`);
- `POST /v1/speech/transcribe` (multipart) ->
  `{text, duration_seconds, provider, cost_usd, budget}`;
- `GET /v1/usage?period=YYYY-MM`.

Errors come in the envelope `{code, message, details, trace_id}`. How the client treats them:
- 429 `budget_exhausted` raises `BudgetExhausted`: the run must stop;
- 429 `rate_limited` (the gateway allows 60 requests a minute per app and endpoint, with no
  Retry-After) waits a minute and retries once; a second one is the call's error;
- any other 4xx/5xx is the call's error, by its envelope code (`http_<status>` without one);
- a transport failure is `unreachable` (`timeout` when the gateway accepted but did not answer in
  `TIMEOUT_S`; its own provider timeout is 30 s).

The client also paces itself to `PACE_LIMIT` calls a minute per endpoint, under the gateway's 60.
The app key is sent only in `Authorization`; nothing here prints or stores it.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

USE_CASE = "eval"
END_USER_ID = "trial"
TIMEOUT_S = 90.0
PACE_LIMIT = 50
PACE_WINDOW_S = 60.0
RATE_LIMIT_WAIT_S = 60.0

UNREACHABLE = "unreachable"
TIMEOUT = "timeout"
RATE_LIMITED = "rate_limited"
BUDGET_EXHAUSTED = "budget_exhausted"
BAD_RESPONSE = "bad_response"
UNAUTHENTICATED = "auth.unauthenticated"


class BudgetExhausted(Exception):
    """The gateway's budget for the trial app (or a cap above it) is used up."""


@dataclass(frozen=True)
class CallResult:
    output: object
    cost_usd: Decimal
    latency_s: float
    error: str | None
    output_tokens: int | None = None  # the gateway's usage.output_tokens (thinking included)


@dataclass(frozen=True)
class SpeechResult:
    text: str
    cost_usd: Decimal
    latency_s: float
    error: str | None
    seconds: float = 0.0  # the gateway's measured length, for the report's cost per minute


class _Pacer:
    """At most `limit` calls in any `window` seconds, per endpoint, by sleeping before a call."""

    def __init__(
        self, clock: Callable[[], float], sleep: Callable[[float], None], limit: int, window: float
    ) -> None:
        self._clock, self._sleep = clock, sleep
        self._limit, self._window = limit, window
        self._calls: dict[str, deque[float]] = {}

    def wait(self, endpoint: str) -> None:
        calls = self._calls.setdefault(endpoint, deque())
        now = self._clock()
        while calls and now - calls[0] >= self._window:
            calls.popleft()
        if len(calls) >= self._limit:
            self._sleep(self._window - (now - calls[0]))
            now = self._clock()
            while calls and now - calls[0] >= self._window:
                calls.popleft()
        calls.append(now)


@dataclass(frozen=True)
class _Answer:
    body: dict[str, Any] | None
    latency_s: float
    error: str | None


def _code(response: httpx.Response) -> str:
    try:
        code = response.json().get("code")
    except (ValueError, AttributeError):
        code = None
    return code if isinstance(code, str) and code else f"http_{response.status_code}"


class GatewayClient:
    def __init__(
        self,
        base_url: str,
        key: str,
        transport: httpx.BaseTransport | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = TIMEOUT_S,
    ) -> None:
        self.base_url = base_url
        self.timeout = timeout
        self._clock, self._sleep = clock, sleep
        self._pacer = _Pacer(clock, sleep, PACE_LIMIT, PACE_WINDOW_S)
        self._http = httpx.Client(
            base_url=base_url,
            transport=transport,
            timeout=timeout,
            headers={"Authorization": f"Bearer {key}"},
        )

    def close(self) -> None:
        self._http.close()

    def _send(self, method: str, path: str, **kwargs: Any) -> _Answer:  # noqa: ANN401
        for attempt in range(2):
            self._pacer.wait(path)
            started = self._clock()
            try:
                response = self._http.request(method, path, **kwargs)
            except httpx.ConnectTimeout:
                return _Answer(None, self._clock() - started, UNREACHABLE)
            except httpx.TimeoutException:
                return _Answer(None, self._clock() - started, TIMEOUT)
            except httpx.TransportError:
                return _Answer(None, self._clock() - started, UNREACHABLE)
            latency = self._clock() - started
            if response.is_success:
                try:
                    body = response.json()
                except ValueError:
                    return _Answer(None, latency, BAD_RESPONSE)
                if not isinstance(body, dict):
                    return _Answer(None, latency, BAD_RESPONSE)
                return _Answer(body, latency, None)
            code = _code(response)
            if response.status_code == 429 and code == BUDGET_EXHAUSTED:
                raise BudgetExhausted
            if response.status_code == 429 and code == RATE_LIMITED and attempt == 0:
                self._sleep(RATE_LIMIT_WAIT_S)
                continue
            return _Answer(None, latency, code)
        raise AssertionError("unreachable")  # pragma: no cover

    def complete(
        self,
        *,
        model: str,
        effort: str | None,
        system: str,
        context: str | None,
        messages: list[dict[str, str]],
        schema: Mapping[str, Any],
    ) -> CallResult:
        """One structured-output call. `effort` is sent only when it is not None."""
        body: dict[str, Any] = {
            "use_case": USE_CASE,
            "end_user_id": END_USER_ID,
            "system": system,
            "context": context,
            "messages": messages,
            "output_schema": dict(schema),
            "model": model,
        }
        if effort is not None:
            body["effort"] = effort
        answer = self._send("POST", "/v1/llm/messages", json=body)
        if answer.error is None and answer.body is not None:
            got = answer.body
            if "output" in got and isinstance(got.get("cost_usd"), int | float):
                usage = got.get("usage")
                tokens = usage.get("output_tokens") if isinstance(usage, dict) else None
                return CallResult(
                    got["output"],
                    _usd(got["cost_usd"]),
                    answer.latency_s,
                    None,
                    tokens if isinstance(tokens, int) and not isinstance(tokens, bool) else None,
                )
            answer = _Answer(None, answer.latency_s, BAD_RESPONSE)
        return CallResult(None, Decimal(0), answer.latency_s, answer.error)

    def transcribe(
        self, *, audio: bytes, mime: str, provider: str, language: str = "ar"
    ) -> SpeechResult:
        """One transcription through `provider` (the eval use case names it per request)."""
        answer = self._send(
            "POST",
            "/v1/speech/transcribe",
            files={"file": ("recording", audio, mime)},
            data={
                "use_case": USE_CASE,
                "end_user_id": END_USER_ID,
                "language": language,
                "provider": provider,
            },
        )
        if answer.error is None and answer.body is not None:
            got = answer.body
            text, cost = got.get("text"), got.get("cost_usd")
            seconds = got.get("duration_seconds", 0.0)
            if (
                isinstance(text, str)
                and isinstance(cost, int | float)
                and isinstance(seconds, int | float)
            ):
                return SpeechResult(text, _usd(cost), answer.latency_s, None, float(seconds))
            answer = _Answer(None, answer.latency_s, BAD_RESPONSE)
        return SpeechResult("", Decimal(0), answer.latency_s, answer.error)

    def usage(self, period: str) -> dict[str, Any]:
        """The trial app's usage in `period` (YYYY-MM); `{"error": code}` when it fails."""
        answer = self._send("GET", "/v1/usage", params={"period": period})
        if answer.error is None and answer.body is not None:
            return answer.body
        return {"error": answer.error}


def _usd(value: float) -> Decimal:
    """The gateway's float dollars as a Decimal, through its shortest repr (0.001, not 0.00100…)."""
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
