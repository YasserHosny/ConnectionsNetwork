"""The voice-add assistant. Admin only; the gateway client lives in gateway.py.

No `from __future__ import annotations` here: SlowAPI wraps `person_draft`, and FastAPI resolves a
wrapped endpoint's string annotations in the wrapper's module, where `Admin` and `Gateway` do not
exist (every parameter would silently become a query parameter).
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from connections_api import db
from connections_api.deps import AdminContext, current_admin
from connections_api.modules.assistant.gateway import (
    AssistantError,
    GatewayClient,
    get_gateway,
    not_configured,
)
from connections_api.modules.assistant.schemas import (
    AssistantStatus,
    AssistantUnavailable,
    PersonDraftRequest,
    PersonDraftResponse,
    Speech,
    TranscribeResponse,
)
from connections_api.modules.assistant.service import draft_person
from connections_api.modules.assistant.vocabulary import load_vocabulary
from connections_api.shared.rate_limit import limiter

logger = logging.getLogger(__name__)

PERSON_DRAFT_LIMIT = "30/minute"
TRANSCRIBE_LIMIT = "20/minute"
MAX_AUDIO_BYTES = 10 * 1024 * 1024

router = APIRouter(prefix="/assistant", tags=["assistant"])

Admin = Annotated[AdminContext, Depends(current_admin)]
Gateway = Annotated[GatewayClient | None, Depends(get_gateway)]

__all__ = ["get_gateway", "router"]


@router.get("/status", response_model=AssistantStatus | AssistantUnavailable)
def assistant_status(admin: Admin, gateway: Gateway) -> AssistantStatus | AssistantUnavailable:
    """What the add form may offer now. A gateway problem is an answer, never an error."""
    if gateway is None:
        return AssistantUnavailable(reason="not_configured")
    try:
        result = gateway.status(str(admin.person_id))
    except AssistantError:
        return AssistantUnavailable(reason="unavailable")
    return AssistantStatus(
        available=result.available,
        speech=Speech(mode=result.speech_mode, language=result.language),
        budget=result.budget,
    )


@router.post("/person-draft", response_model=PersonDraftResponse)
@limiter.limit(PERSON_DRAFT_LIMIT)
def person_draft(
    request: Request, body: PersonDraftRequest, admin: Admin, gateway: Gateway
) -> PersonDraftResponse:
    """One turn of voice add: the admin's utterance and the form so far in, form changes out.

    The gateway call can take up to 45 s, so no database connection is held across it: the
    vocabulary is read in a short transaction of its own, which is closed before the call.
    The log line carries the outcome and counts only, never the utterance, form, history or reply.
    """
    try:
        if gateway is None:
            raise not_configured()
        with db.user_tx(admin.claims) as conn:
            vocabulary = load_vocabulary(conn)
        response = draft_person(
            gateway=gateway, vocabulary=vocabulary, admin_person_id=admin.person_id, req=body
        )
    except AssistantError as exc:
        _log_outcome(exc.status_code, exc.code)
        raise
    _log_outcome(200, "ok", response.dropped_count, len(response.new_skills))
    return response


@router.post("/transcribe", response_model=TranscribeResponse)
@limiter.limit(TRANSCRIBE_LIMIT)
def transcribe(
    request: Request,
    admin: Admin,
    gateway: Gateway,
    file: Annotated[UploadFile, File()],
    language: Annotated[str | None, Form(max_length=16)] = None,
) -> TranscribeResponse:
    """Server speech mode: one recording in, its transcript out.

    Starlette spools the whole multipart body to a temporary file before this function runs, and
    before the admin check: Nginx (11m on this path) and the BodySizeLimit middleware
    (shared/body_limit.py, 11 MiB) bound it, so an unauthenticated caller cannot make the API
    spool more. Here at most MAX_AUDIO_BYTES + 1 bytes are read, so audio over 10 MiB is refused
    (413) before the gateway is called. The gateway decides which formats and lengths it
    supports. The log line carries the outcome and the size only, never the audio or the
    transcript.
    """
    size = 0
    try:
        if gateway is None:
            raise not_configured()
        audio = file.file.read(MAX_AUDIO_BYTES + 1)
        size = len(audio)
        if size > MAX_AUDIO_BYTES:
            raise AssistantError(413, "audio_too_large", "The recording is too large.")
        if size == 0:
            raise AssistantError(422, "audio_empty", "The recording is empty.")
        result = gateway.transcribe(
            end_user_id=str(admin.person_id),
            audio=audio,
            mime=file.content_type or "application/octet-stream",
            language=language or None,
        )
    except AssistantError as exc:
        _log_transcribe(exc.status_code, exc.code, size)
        raise
    _log_transcribe(200, "ok", size)
    return TranscribeResponse(text=result.text, budget=result.budget)


def _log_transcribe(status: int, code: str, size: int) -> None:
    logger.info("assistant transcribe", extra={"status": status, "code": code, "bytes": size})


def _log_outcome(status: int, code: str, dropped_count: int = 0, new_skills_count: int = 0) -> None:
    logger.info(
        "assistant person-draft",
        extra={
            "status": status,
            "code": code,
            "dropped_count": dropped_count,
            "new_skills_count": new_skills_count,
        },
    )
