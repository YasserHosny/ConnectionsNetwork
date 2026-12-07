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
    delete_claimed_upload,
    finish_upload,
    pending_key,
    pending_prefix,
    release_upload,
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

    1. One transaction checks the person and claims the upload: its row is marked with the card
       folder (`card_prefix`) the objects are moving to. An unknown, expired or already claimed
       upload is 404 `card_upload_not_found`, except a repeated Save of an upload this person's
       card was already saved from, which answers with that card.
    2. Each object is moved from the pending prefix to the card folder.
    3. One transaction deletes the claimed row and inserts the `person_card` row.

    The card row exists only once every object is in place, so no card names a missing object;
    while the objects move, the claimed row names their folder, so a Save the API never finishes
    is swept with its card folder after 24 hours. Any failure after the claim moves the objects
    back (including one whose move reported a failure but may have happened) and releases the
    claim (Save can be retried); if that fails too, both folders are deleted (the admin scans
    again). A failed move answers 503 `cards_unavailable`; a person deleted meanwhile 404.

    A database error may come after the server committed (the connection dropped while COMMIT
    was answered). At step 1 the claim is released again if it carries this attempt's folder, so
    the upload stays attachable. At step 3 a new transaction first looks for the card: when it is
    there, the Save answers with it and nothing is undone. When even that cannot be told,
    nothing is undone either: the claimed row stays and the sweep deletes both folders if no card
    was saved. Cleanup after a failed undo deletes only while the row carries this attempt's
    claim (`_discard_claimed`).
    """
    card_id = uuid4()
    prefix = card_prefix(admin.network_id, person_id, card_id)
    try:
        with db.user_tx(admin.claims) as conn:
            _require_person(conn, person_id)
            upload = claim_upload(conn, upload_id, prefix)
            if upload is None:
                existing = _card_saved_from(conn, person_id, upload_id)
                if existing is not None:
                    return existing
                raise CardUploadNotFoundError()
    except psycopg.Error:
        _release_quietly(admin, upload_id, prefix)
        raise
    logger.info(
        "card attach claimed", extra={"card_upload_id": str(upload_id), "card_prefix": prefix}
    )

    _move_in(admin, storage, upload, prefix)

    try:
        with db.user_tx(admin.claims) as conn:
            if not finish_upload(conn, upload_id, prefix):
                raise _UploadSwept()
            row = conn.execute(
                "insert into public.person_card (id, network_id, person_id, upload_prefix,"
                "                                has_back, created_by_person_id, card_upload_id)"
                " values (%s, %s, %s, %s, %s, %s, %s) returning id, scanned_at, has_back",
                (
                    card_id,
                    admin.network_id,
                    person_id,
                    prefix,
                    upload.has_back,
                    admin.person_id,
                    upload_id,
                ),
            ).fetchone()
    except _UploadSwept:
        _delete_quietly(storage, prefix, card_upload_id=upload_id)
        raise CardUploadNotFoundError() from None
    except psycopg.Error as exc:
        logger.warning(
            "card attach insert failed: %s",
            type(exc).__name__,
            extra={"card_upload_id": str(upload_id)},
        )
        try:
            saved = _card_saved(admin, person_id, upload_id)
        except psycopg.Error as check:
            logger.warning(
                "card attach check failed: %s",
                type(check).__name__,
                extra={"card_upload_id": str(upload_id)},
            )
            raise exc from None
        if saved is not None:
            logger.info(
                "card attached despite a commit error",
                extra={"card_id": str(saved.id), "card_upload_id": str(upload_id)},
            )
            return saved
        _undo_moves(admin, storage, upload, prefix, list(upload.sides))
        if isinstance(exc, errors.ForeignKeyViolation):
            raise NotFoundError() from None
        raise
    assert row is not None
    logger.info("card attached", extra={"card_id": str(card_id), "card_upload_id": str(upload_id)})
    return CardOut(id=row[0], scanned_at=row[1], has_back=row[2])


def _release_quietly(admin: AdminContext, upload_id: UUID, prefix: str) -> None:
    """Undo a claim whose transaction failed, in case it committed: only this attempt's (the
    update waits for that transaction and matches `prefix`). A failure is logged; the claim then
    stays until the sweep."""
    try:
        with db.user_tx(admin.claims) as conn:
            release_upload(conn, upload_id, prefix)
    except psycopg.Error as exc:
        logger.warning(
            "card attach release failed: %s",
            type(exc).__name__,
            extra={"card_upload_id": str(upload_id)},
        )


class _UploadSwept(Exception):
    """The claimed row was gone at the final step: roll back, insert no card."""


def _card_saved(admin: AdminContext, person_id: UUID, upload_id: UUID) -> CardOut | None:
    """The card saved from the upload, looked up in a transaction of its own."""
    with db.user_tx(admin.claims) as conn:
        return _card_saved_from(conn, person_id, upload_id)


def _card_saved_from(conn: Conn, person_id: UUID, upload_id: UUID) -> CardOut | None:
    row = conn.execute(
        "select id, scanned_at, has_back from public.person_card"
        " where card_upload_id = %s and person_id = %s",
        (upload_id, person_id),
    ).fetchone()
    return None if row is None else CardOut(id=row[0], scanned_at=row[1], has_back=row[2])


def _move_in(admin: AdminContext, storage: CardStorage, upload: PendingUpload, prefix: str) -> None:
    moved: list[Side] = []
    for side in upload.sides:
        try:
            storage.move(pending_key(admin.network_id, upload.id, side), f"{prefix}/{side}.jpg")
        except StorageError as exc:
            logger.warning(
                "card attach move failed",
                extra={"card_upload_id": str(upload.id), "operation": exc.operation},
            )
            _undo_moves(admin, storage, upload, prefix, moved, uncertain=side)
            raise CardsUnavailableError() from None
        moved.append(side)


def _undo_moves(
    admin: AdminContext,
    storage: CardStorage,
    upload: PendingUpload,
    prefix: str,
    moved: list[Side],
    *,
    uncertain: Side | None = None,
) -> None:
    """Put the upload back in pending and release the claim; when that is impossible, discard it.

    `uncertain` is the side whose move failed: Storage may have moved it before the failure
    (a timeout), so it is moved back too, and a missing object there just means it never moved.

    A step-3 COMMIT whose answer was lost may land while this runs (its row lock holds the
    release until it does). So whenever the claim cannot be released, the card is looked up
    first: a card saved from the upload gets its photos back (`_give_back`), and nothing is
    deleted. Without a card, a claim that is gone (swept) has the photos just put in pending
    deleted, and a failed undo discards the upload: both folders, then the row; a delete that
    fails leaves the row claimed, and the 24-hour sweep deletes both folders later.
    """
    pending = pending_prefix(admin.network_id, upload.id)
    try:
        if uncertain is not None:
            storage.move(
                f"{prefix}/{uncertain}.jpg",
                pending_key(admin.network_id, upload.id, uncertain),
                missing_ok=True,
            )
        for side in moved:
            storage.move(f"{prefix}/{side}.jpg", pending_key(admin.network_id, upload.id, side))
        with db.user_tx(admin.claims) as conn:
            if release_upload(conn, upload.id, prefix):
                return
            # Read after the release: it waited for any COMMIT still holding the row.
            saved_prefix = _saved_card_prefix(conn, upload.id)
    except (StorageError, psycopg.Error) as exc:
        logger.warning(
            "card attach undo failed: %s",
            type(exc).__name__,
            extra={"card_upload_id": str(upload.id)},
        )
        _discard_claimed(admin, storage, upload, prefix)
        return
    if saved_prefix is not None:
        _give_back(admin, storage, upload, saved_prefix)
        return
    # The claim is gone (swept) and no card was saved: nothing would find these objects again.
    logger.warning("card attach claim lost", extra={"card_upload_id": str(upload.id)})
    _delete_quietly(storage, pending, card_upload_id=upload.id)


def _discard_claimed(
    admin: AdminContext, storage: CardStorage, upload: PendingUpload, prefix: str
) -> None:
    """Delete both folders, then the row, while the row still carries this attempt's claim.

    The undo may have failed after its release committed (the answer was lost): the row is then
    unclaimed, or claimed by a retry under another folder, and the upload is left alone. A card
    saved from the upload after all gets its photos back. When none of this can be told, nothing
    is deleted (a claimed row is the sweep's). A row that is gone with no card was swept: what is
    left in either folder belongs to nothing and is deleted."""
    try:
        with db.user_tx(admin.claims) as conn:
            # The lock waits for a lost COMMIT still open on the server, as the release does, so
            # the reads below see what it wrote.
            row = conn.execute(
                "select card_prefix from public.card_upload where id = %s for update", (upload.id,)
            ).fetchone()
            saved_prefix = _saved_card_prefix(conn, upload.id) if row is None else None
    except psycopg.Error as exc:
        logger.warning(
            "card attach check failed: %s",
            type(exc).__name__,
            extra={"card_upload_id": str(upload.id)},
        )
        return
    if saved_prefix is not None:
        _give_back(admin, storage, upload, saved_prefix)
        return
    if row is not None and row[0] != prefix:
        logger.warning("card attach claim released", extra={"card_upload_id": str(upload.id)})
        return
    pending = pending_prefix(admin.network_id, upload.id)
    deleted = [
        _delete_quietly(storage, folder, card_upload_id=upload.id) for folder in (prefix, pending)
    ]
    if not all(deleted) or row is None:
        return
    try:
        with db.user_tx(admin.claims) as conn:
            delete_claimed_upload(conn, upload.id, prefix)
    except psycopg.Error as exc:
        logger.warning(
            "card attach discard failed: %s",
            type(exc).__name__,
            extra={"card_upload_id": str(upload.id)},
        )


def _saved_card_prefix(conn: Conn, upload_id: UUID) -> str | None:
    """The folder of the card saved from the upload, if one was (whichever person it is on now)."""
    row = conn.execute(
        "select upload_prefix from public.person_card where card_upload_id = %s", (upload_id,)
    ).fetchone()
    return None if row is None else str(row[0])


def _give_back(
    admin: AdminContext, storage: CardStorage, upload: PendingUpload, card_folder: str
) -> None:
    """A card was saved from the upload after all: move every photo the undo put in pending back
    to the card's folder (a side already there is skipped). Never deletes. When Storage fails the
    rest stay in pending, logged at error level for the runbook's reconciliation."""
    try:
        for side in upload.sides:
            storage.move(
                pending_key(admin.network_id, upload.id, side),
                f"{card_folder}/{side}.jpg",
                missing_ok=True,
            )
    except StorageError as exc:
        logger.error(
            "card attach give-back failed",
            extra={"card_upload_id": str(upload.id), "operation": exc.operation},
        )
        return
    logger.warning("card attach undo met a saved card", extra={"card_upload_id": str(upload.id)})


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


def _delete_quietly(storage: CardStorage, prefix: str, **ids: UUID) -> bool:
    """Delete a folder; False (logged, not raised) when Storage fails."""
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
        return False
    return True


def _require_person(conn: Conn, person_id: UUID) -> None:
    if conn.execute("select 1 from public.person where id = %s", (person_id,)).fetchone() is None:
        raise NotFoundError()
