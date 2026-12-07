"""A cap on the upload routes' request bodies, enforced before FastAPI parses the form.

FastAPI parses a multipart form (Starlette spools the file to disk) before it resolves any
dependency, so `current_admin` and the rate limiter run only after the whole body has been
taken. Without a cap an unauthenticated caller could make the API spool whatever Nginx lets
through. This pure ASGI middleware answers a declared Content-Length over the cap with 413
`request_too_large` without calling the app, and counts a body sent without one (chunked) as it
is read, cutting it off at the chunk that passes the cap. The app then sees a disconnect;
anything it answers to that is dropped, since the 413 has already gone out.

Only the paths in `limits` are capped here; Nginx caps the rest of /api/ at 1m
(infra/nginx/nginx.conf). Each cap matches Nginx's for that one path. Transcribe: 11m, the 10 MiB
audio limit plus room for the form fields and multipart framing. Card draft: 4m, two photos of
1 500 000 bytes and a 200 000-byte thumbnail, plus the JSON payload and framing.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from connections_api.errors import ErrorEnvelope
from connections_api.shared.logging import get_trace_id

MiB = 1024 * 1024

TRANSCRIBE_PATH = "/api/v1/assistant/transcribe"
TRANSCRIBE_BODY_LIMIT = 11 * MiB

CARD_DRAFT_PATH = "/api/v1/assistant/card-draft"
CARD_DRAFT_BODY_LIMIT = 4 * MiB


class BodySizeLimit:
    """Refuses a request body over its path's cap with 413 `request_too_large`."""

    def __init__(self, app: ASGIApp, *, limits: Mapping[str, int]) -> None:
        self._app = app
        self._limits = dict(limits)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = self._limits.get(scope.get("path", "")) if scope["type"] == "http" else None
        if limit is None:
            await self._app(scope, receive, send)
            return
        declared = _content_length(scope)
        if declared is not None and declared > limit:
            await _too_large(scope, receive, send)
            return

        received = 0
        refused = False  # this middleware sent the 413
        started = False  # the app started its own response

        async def capped_receive() -> Message:
            nonlocal received, refused
            if refused:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    if not started:
                        refused = True
                        await _too_large(scope, receive, send)
                    # Stop here either way: the app reads no further than the cap.
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if refused:
                return  # the 413 already went out; the app's answer to the disconnect is dropped
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        await self._app(scope, capped_receive, guarded_send)


def _content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", ()):
        if name == b"content-length":
            text = value.decode("latin-1").strip()
            return int(text) if text.isdigit() else None
    return None


async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
    envelope = ErrorEnvelope(
        code="request_too_large",
        message="The request is too large.",
        details=None,
        trace_id=get_trace_id(),
    )
    # Connection: close, so the server drops the connection rather than reading on through the
    # rest of the body to find the next request.
    response: Any = JSONResponse(
        status_code=413,
        content=envelope.model_dump(mode="json"),
        headers={"Connection": "close"},
    )
    await response(scope, receive, send)
