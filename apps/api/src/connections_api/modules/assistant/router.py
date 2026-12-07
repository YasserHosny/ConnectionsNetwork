"""The voice-add and card-scan assistant. Admin only; the gateway client lives in gateway.py.

No `from __future__ import annotations` here: SlowAPI wraps `person_draft`, and FastAPI resolves a
wrapped endpoint's string annotations in the wrapper's module, where `Admin` and `Gateway` do not
exist (every parameter would silently become a query parameter).
"""

import logging
from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from connections_api import db
from connections_api.deps import AdminContext, current_admin
from connections_api.modules.assistant.card_prompt import CardImage
from connections_api.modules.assistant.card_uploads import (
    ExpiredUpload,
    Side,
    create_upload,
    delete_uploads,
    expired_uploads,
    pending_key,
    pending_prefix,
)
from connections_api.modules.assistant.gateway import (
    AssistantError,
    GatewayClient,
    get_gateway,
    not_configured,
)
from connections_api.modules.assistant.schemas import (
    AssistantStatus,
    AssistantUnavailable,
    CardDraftRequest,
    CardDraftResponse,
    PersonDraftRequest,
    PersonDraftResponse,
    Speech,
    TranscribeResponse,
)
from connections_api.modules.assistant.service import draft_card, draft_person
from connections_api.modules.assistant.vocabulary import load_vocabulary
from connections_api.shared.rate_limit import limiter
from connections_api.shared.storage import CardStorage, StorageError, get_storage

logger = logging.getLogger(__name__)

PERSON_DRAFT_LIMIT = "30/minute"
TRANSCRIBE_LIMIT = "20/minute"
CARD_DRAFT_LIMIT = "10/minute"
MAX_AUDIO_BYTES = 10 * 1024 * 1024
# The web re-encodes every card photo as a JPEG (the bucket takes image/jpeg only).
MAX_IMAGE_BYTES = 1_500_000
MAX_THUMB_BYTES = 200_000
JPEG = "image/jpeg"
_JPEG_SOI = b"\xff\xd8\xff"

router = APIRouter(prefix="/assistant", tags=["assistant"])

Admin = Annotated[AdminContext, Depends(current_admin)]
Gateway = Annotated[GatewayClient | None, Depends(get_gateway)]
Storage = Annotated[CardStorage | None, Depends(get_storage)]

__all__ = ["get_gateway", "get_storage", "router"]


@router.get("/status", response_model=AssistantStatus | AssistantUnavailable)
def assistant_status(
    admin: Admin, gateway: Gateway, storage: Storage
) -> AssistantStatus | AssistantUnavailable:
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
        cards=result.available and storage is not None,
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


@router.post("/card-draft", response_model=CardDraftResponse)
@limiter.limit(CARD_DRAFT_LIMIT)
def card_draft(
    request: Request,
    admin: Admin,
    gateway: Gateway,
    storage: Storage,
    front: Annotated[UploadFile, File()],
    thumb: Annotated[UploadFile, File()],
    payload: Annotated[str, Form()],
    back: Annotated[UploadFile | None, File()] = None,
) -> CardDraftResponse:
    """A card scan: the photos (JPEG) and person-draft's JSON in, form changes and an upload id out.

    The photos are kept as a pending upload (a `card_upload` row, its objects under the pending
    prefix) so that Save attaches them without a second upload; the front and back go to the
    gateway's person_scan use case, the thumbnail is only stored. When the turn fails after the
    upload was made, the row and its objects are deleted again. Each scan also deletes the
    network's two oldest pending uploads older than 24 hours (`EXPIRED_BATCH`).

    A plain `def`, run in the threadpool: the Storage client is synchronous. No database
    connection is held across a Storage or gateway call. As for transcribe, Nginx (4m) and
    BodySizeLimit (4 MiB) bound the body before the admin check. The log line carries the
    outcome, the upload id and the byte sizes only, never an image, the form or the reply.
    """
    sizes: dict[str, int] = {}
    mode: str | None = None
    upload_id: UUID | None = None
    try:
        if storage is None:
            raise cards_not_configured()
        if gateway is None:
            raise not_configured()
        body = _card_request(payload)
        mode = body.mode
        photos: dict[Side, bytes] = {"front": _read_jpeg(front, MAX_IMAGE_BYTES)}
        if back is not None:
            photos["back"] = _read_jpeg(back, MAX_IMAGE_BYTES)
        photos["thumb"] = _read_jpeg(thumb, MAX_THUMB_BYTES)
        sizes = {side: len(data) for side, data in photos.items()}

        with db.user_tx(admin.claims) as conn:
            upload_id = create_upload(
                conn,
                network_id=admin.network_id,
                created_by=admin.person_id,
                has_back="back" in photos,
            )
            expired = expired_uploads(conn, admin.network_id)
            vocabulary = load_vocabulary(conn)
        _store(storage, admin.network_id, upload_id, photos)
        _delete_expired(admin, storage, expired)
        response = draft_card(
            gateway=gateway,
            vocabulary=vocabulary,
            admin_person_id=admin.person_id,
            req=body,
            images=[
                CardImage(media_type=JPEG, data=photos[side])
                for side in ("front", "back")
                if side in photos
            ],
            today=_today(),
            upload_id=upload_id,
        )
    except AssistantError as exc:
        if upload_id is not None:
            assert storage is not None
            _discard(admin, storage, upload_id)
        _log_card(exc.status_code, exc.code, mode, sizes, upload_id)
        raise
    _log_card(200, "ok", mode, sizes, upload_id, response.dropped_count, len(response.new_skills))
    return response


def cards_not_configured() -> AssistantError:
    return AssistantError(503, "cards_not_configured", "Card scanning is not set up.")


def _cards_unavailable() -> AssistantError:
    return AssistantError(503, "cards_unavailable", "Card storage is unavailable.")


# The admins are in Egypt: the date on a card's notes block is theirs, not UTC's (which is the day
# before between midnight and 02:00/03:00 Cairo time).
_ADMIN_TZ = ZoneInfo("Africa/Cairo")


def _today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(_ADMIN_TZ).date()


def _card_request(payload: str) -> CardDraftRequest:
    """The `payload` part, checked like a JSON body: a 422 names the field under body.payload."""
    try:
        return CardDraftRequest.model_validate_json(payload)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_input=False, include_context=False)
        raise RequestValidationError(
            [{**e, "loc": ("body", "payload", *e["loc"])} for e in errors]
        ) from None


def _read_jpeg(upload: UploadFile, limit: int) -> bytes:
    """The part's bytes: 415 unless it is a JPEG (type and SOI marker), 413 over `limit`."""
    if upload.content_type != JPEG:
        raise _unsupported_image()
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise AssistantError(413, "image_too_large", "The photo is too large.")
    if not data.startswith(_JPEG_SOI):
        raise _unsupported_image()
    return data


def _unsupported_image() -> AssistantError:
    return AssistantError(415, "unsupported_image", "That image format is not supported.")


def _store(
    storage: CardStorage, network_id: UUID, upload_id: UUID, photos: dict[Side, bytes]
) -> None:
    try:
        for side, data in photos.items():
            storage.put(pending_key(network_id, upload_id, side), data, JPEG)
    except StorageError:
        raise _cards_unavailable() from None


def _delete_expired(
    admin: AdminContext, storage: CardStorage, expired: list[ExpiredUpload]
) -> None:
    """Delete expired uploads' objects, then the rows of those whose objects are gone: at most
    `EXPIRED_BATCH` (2) a scan, the oldest first, so the scan still has its time for the gateway
    under the proxy timeout and a backlog drains over the next scans. An upload
    a Save claimed and never finished also has its card folder deleted (only ever one in the
    admin's own network). A Storage failure keeps that row, so a later scan tries again.
    Housekeeping never fails the scan: every failure is logged (ids and an operation name
    only), never raised."""
    removed: list[UUID] = []
    for old in expired:
        prefixes = [pending_prefix(admin.network_id, old.id)]
        if old.card_prefix is not None:
            if old.card_prefix.startswith(f"{admin.network_id}/"):
                prefixes.append(old.card_prefix)
            else:
                logger.warning(
                    "card upload cleanup skipped a folder outside the network",
                    extra={"card_upload_id": str(old.id)},
                )
        try:
            for prefix in prefixes:
                storage.delete_prefix(prefix)
        except StorageError as exc:
            logger.warning(
                "card upload cleanup failed",
                extra={"card_upload_id": str(old.id), "operation": exc.operation},
            )
            continue
        removed.append(old.id)
    if not removed:
        return
    try:
        with db.user_tx(admin.claims) as conn:
            delete_uploads(conn, removed)
    except psycopg.Error as exc:
        logger.warning("card upload cleanup failed: %s", type(exc).__name__)


def _discard(admin: AdminContext, storage: CardStorage, upload_id: UUID) -> None:
    """Undo a failed scan's upload: its objects, then its row, as `_delete_expired` does. When the
    objects cannot be deleted the row is kept, so the sweep finds them once it expires. A failure
    here is logged, so the scan's own error is the one the admin sees."""
    try:
        storage.delete_prefix(pending_prefix(admin.network_id, upload_id))
    except StorageError as exc:
        logger.warning(
            "card upload discard failed",
            extra={"card_upload_id": str(upload_id), "operation": exc.operation},
        )
        return
    try:
        with db.user_tx(admin.claims) as conn:
            delete_uploads(conn, [upload_id])
    except Exception as exc:
        logger.warning(
            "card upload discard failed: %s",
            type(exc).__name__,
            extra={"card_upload_id": str(upload_id)},
        )


def _log_card(
    status: int,
    code: str,
    mode: str | None,
    sizes: dict[str, int],
    upload_id: UUID | None,
    dropped_count: int = 0,
    new_skills_count: int = 0,
) -> None:
    logger.info(
        "assistant card-draft",
        extra={
            "status": status,
            "code": code,
            "mode": mode,
            "card_upload_id": None if upload_id is None else str(upload_id),
            "front_bytes": sizes.get("front"),
            "back_bytes": sizes.get("back"),
            "thumb_bytes": sizes.get("thumb"),
            "dropped_count": dropped_count,
            "new_skills_count": new_skills_count,
        },
    )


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
