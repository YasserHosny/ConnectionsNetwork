"""A person's cards: the `person_card` rows and their objects in the private bucket.

A card's objects live under its row's `upload_prefix` (`{network_id}/{person_id}/{card_id}`, with
front.jpg, back.jpg when `has_back`, and thumb.jpg below it). Objects are always found through
`upload_prefix`, never rebuilt from the card's current person: a merge moves the row to the kept
person and leaves the objects under the dropped person's folder.

Every query runs as the admin under RLS (`db.user_tx`), so a person or card of another network
is simply not found, and no database transaction is held across a Storage call. Log lines carry
ids, prefixes (made of ids) and Storage operation names only: never image bytes.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import errors

from connections_api import db
from connections_api.deps import AdminContext
from connections_api.errors import NotFoundError, ServiceUnavailableError
from connections_api.modules.assistant.card_uploads import (
    PendingUpload,
    Side,
    claim_upload,
    pending_key,
    pending_prefix,
    restore_upload,
)
from connections_api.modules.cards.schemas import CardOut
from connections_api.shared.storage import CardStorage, StorageError

logger = logging.getLogger(__name__)

type Conn = psycopg.Connection[Any]


class CardUploadNotFoundError(NotFoundError):
    code = "card_upload_not_found"
    safe_message = "The scan was not found or has expired. Scan the card again."


class CardImageMissingError(NotFoundError):
    code = "card_image_missing"
    safe_message = "The card image is unavailable."


class CardsNotConfiguredError(ServiceUnavailableError):
    code = "cards_not_configured"
    safe_message = "Card scanning is not set up."


class CardsUnavailableError(ServiceUnavailableError):
    code = "cards_unavailable"
    safe_message = "Card storage is unavailable."


def card_prefix(network_id: UUID, person_id: UUID, card_id: UUID) -> str:
    return f"{network_id}/{person_id}/{card_id}"


def require_storage(storage: CardStorage | None) -> CardStorage:
    if storage is None:
        raise CardsNotConfiguredError()
    return storage


# -- attach -------------------------------------------------------------------------------------


def attach_card(
    admin: AdminContext, storage: CardStorage, person_id: UUID, upload_id: UUID
) -> CardOut:
    """Move a pending upload's objects to a new card of the person, then insert its row.

    1. One transaction checks the person and claims the upload (deletes its row): a second Save
       of the same upload finds nothing (404 `card_upload_not_found`), as does an expired one.
    2. Each object is moved from the pending prefix to the card's prefix.
    3. A second transaction inserts the `person_card` row.

    The row is inserted only after every object is in place, so no card ever names a missing
    object. A failed move moves the objects already moved back and restores the upload's row
    (503 `cards_unavailable`; Save can be retried). If moving back fails too, the upload is
    discarded: both prefixes are deleted and the row stays gone (the admin scans again). A
    failed insert deletes the moved objects; a person deleted meanwhile answers 404.
    """
    with db.user_tx(admin.claims) as conn:
        _require_person(conn, person_id)
        upload = claim_upload(conn, upload_id)
        if upload is None:
            raise CardUploadNotFoundError()

    card_id = uuid4()
    prefix = card_prefix(admin.network_id, person_id, card_id)
    _move_in(admin, storage, upload, prefix)

    try:
        with db.user_tx(admin.claims) as conn:
            row = conn.execute(
                "insert into public.person_card"
                " (id, network_id, person_id, upload_prefix, has_back, created_by_person_id)"
                " values (%s, %s, %s, %s, %s, %s) returning id, scanned_at, has_back",
                (card_id, admin.network_id, person_id, prefix, upload.has_back, admin.person_id),
            ).fetchone()
    except psycopg.Error as exc:
        _delete_quietly(storage, prefix, card_id=card_id)
        if isinstance(exc, errors.ForeignKeyViolation):
            raise NotFoundError() from None
        raise
    assert row is not None
    logger.info(
        "card attached",
        extra={"card_id": str(card_id), "card_upload_id": str(upload_id)},
    )
    return CardOut(id=row[0], scanned_at=row[1], has_back=row[2])


def _move_in(admin: AdminContext, storage: CardStorage, upload: PendingUpload, prefix: str) -> None:
    moved: list[Side] = []
    try:
        for side in upload.sides:
            storage.move(pending_key(admin.network_id, upload.id, side), f"{prefix}/{side}.jpg")
            moved.append(side)
    except StorageError as exc:
        logger.warning(
            "card attach move failed",
            extra={"card_upload_id": str(upload.id), "operation": exc.operation},
        )
        _undo_moves(admin, storage, upload, prefix, moved)
        raise CardsUnavailableError() from None


def _undo_moves(
    admin: AdminContext,
    storage: CardStorage,
    upload: PendingUpload,
    prefix: str,
    moved: list[Side],
) -> None:
    """Put the upload back as it was; when that is impossible, discard it entirely."""
    try:
        for side in moved:
            storage.move(f"{prefix}/{side}.jpg", pending_key(admin.network_id, upload.id, side))
        with db.user_tx(admin.claims) as conn:
            restore_upload(conn, upload)
        return
    except (StorageError, psycopg.Error) as exc:
        logger.warning(
            "card attach undo failed: %s",
            type(exc).__name__,
            extra={"card_upload_id": str(upload.id)},
        )
    _delete_quietly(storage, prefix, card_upload_id=upload.id)
    _delete_quietly(storage, pending_prefix(admin.network_id, upload.id), card_upload_id=upload.id)


# -- list and serve -----------------------------------------------------------------------------


def list_cards(conn: Conn, person_id: UUID) -> list[CardOut]:
    """The person's cards, newest first."""
    _require_person(conn, person_id)
    rows = conn.execute(
        "select id, scanned_at, has_back from public.person_card where person_id = %s"
        " order by scanned_at desc, id desc",
        (person_id,),
    ).fetchall()
    return [CardOut(id=r[0], scanned_at=r[1], has_back=r[2]) for r in rows]


def read_image(
    admin: AdminContext, storage: CardStorage, person_id: UUID, card_id: UUID, side: Side
) -> bytes:
    """One side's JPEG bytes. 404 `not_found` for an unknown card (or person, or another
    network's), and for the back of a card without one; 404 `card_image_missing` when the row
    exists but its object does not (there is no backup of card images)."""
    with db.user_tx(admin.claims) as conn:
        row = conn.execute(
            "select upload_prefix, has_back from public.person_card"
            " where id = %s and person_id = %s",
            (card_id, person_id),
        ).fetchone()
    if row is None:
        raise NotFoundError()
    prefix, has_back = row
    if side == "back" and not has_back:
        raise NotFoundError()
    try:
        data = storage.get(f"{prefix}/{side}.jpg")
    except StorageError:
        raise CardsUnavailableError() from None
    if data is None:
        logger.warning("card image missing", extra={"card_id": str(card_id), "side": side})
        raise CardImageMissingError()
    return data


# -- deleting a person --------------------------------------------------------------------------


def delete_card_objects(storage: CardStorage | None, prefixes: Iterable[str]) -> None:
    """Delete the objects of a deleted person's cards. Called only after the deletion committed.

    Never raises: the person is already gone, and a Storage failure (or storage not being set
    up) only leaves objects behind, which the log names by prefix for a manual cleanup.
    """
    for prefix in prefixes:
        if storage is None:
            logger.warning("card objects left behind: no storage", extra={"card_prefix": prefix})
            continue
        _delete_quietly(storage, prefix)


def _delete_quietly(storage: CardStorage, prefix: str, **ids: UUID) -> None:
    try:
        storage.delete_prefix(prefix)
    except StorageError as exc:
        logger.warning(
            "card objects delete failed",
            extra={
                "card_prefix": prefix,
                "operation": exc.operation,
                **{key: str(value) for key, value in ids.items()},
            },
        )


def _require_person(conn: Conn, person_id: UUID) -> None:
    if conn.execute("select 1 from public.person where id = %s", (person_id,)).fetchone() is None:
        raise NotFoundError()
