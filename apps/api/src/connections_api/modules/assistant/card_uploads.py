"""Pending card scans: the `card_upload` rows (migration 20261207000002) and their object keys.

A scan's photos wait in the bucket under `{network_id}/pending/{upload_id}/` until Save attaches
them to a person (card-scan plan, Task 7). Uploads never attached are deleted after 24 hours by
a later scan in the same network. Every function runs in the caller's transaction, as the admin
under RLS, so it only ever sees that admin's network.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import psycopg

Side = Literal["front", "back", "thumb"]

# How many expired uploads one scan deletes: bounds the Storage calls a scan makes before its
# gateway call. A scan is rate limited to 10 a minute, so the cleanup always keeps up.
EXPIRED_BATCH = 10

# The one definition of an expired upload: the cleanup deletes these, and Save refuses them.
_EXPIRED = "created_at < now() - interval '24 hours'"


@dataclass(frozen=True)
class PendingUpload:
    """A `card_upload` row, as `claim_upload` took it (and `restore_upload` puts it back)."""

    id: UUID
    network_id: UUID
    has_back: bool
    created_at: datetime
    created_by_person_id: UUID | None

    @property
    def sides(self) -> tuple[Side, ...]:
        return ("front", "back", "thumb") if self.has_back else ("front", "thumb")


def pending_prefix(network_id: UUID, upload_id: UUID) -> str:
    return f"{network_id}/pending/{upload_id}"


def pending_key(network_id: UUID, upload_id: UUID, side: Side) -> str:
    return f"{pending_prefix(network_id, upload_id)}/{side}.jpg"


def create_upload(
    conn: psycopg.Connection[Any], *, network_id: UUID, created_by: UUID, has_back: bool
) -> UUID:
    row = conn.execute(
        "insert into public.card_upload (network_id, has_back, created_by_person_id)"
        " values (%s, %s, %s) returning id",
        (network_id, has_back, created_by),
    ).fetchone()
    assert row is not None
    upload_id: UUID = row[0]
    return upload_id


def expired_uploads(conn: psycopg.Connection[Any], network_id: UUID) -> list[UUID]:
    """The oldest of the network's uploads created more than 24 hours ago, at most a batch."""
    rows = conn.execute(
        f"select id from public.card_upload where network_id = %s and {_EXPIRED}"  # noqa: S608
        " order by created_at limit %s",
        (network_id, EXPIRED_BATCH),
    ).fetchall()
    return [row[0] for row in rows]


def delete_uploads(conn: psycopg.Connection[Any], ids: Sequence[UUID]) -> None:
    conn.execute("delete from public.card_upload where id = any(%s)", (list(ids),))


def claim_upload(conn: psycopg.Connection[Any], upload_id: UUID) -> PendingUpload | None:
    """Delete the upload's row and return it, or None when it is unknown or expired.

    Deleting is the claim: of two Saves of one upload, only one gets the row. An expired row is
    left for the cleanup, which deletes its objects too.
    """
    row = conn.execute(
        f"delete from public.card_upload where id = %s and not ({_EXPIRED})"  # noqa: S608
        " returning id, network_id, has_back, created_at, created_by_person_id",
        (upload_id,),
    ).fetchone()
    return None if row is None else PendingUpload(*row)


def restore_upload(conn: psycopg.Connection[Any], upload: PendingUpload) -> None:
    """Put a claimed row back as it was (same id and age), so the upload can be saved again."""
    conn.execute(
        "insert into public.card_upload"
        " (id, network_id, has_back, created_at, created_by_person_id)"
        " values (%s, %s, %s, %s, %s)",
        (
            upload.id,
            upload.network_id,
            upload.has_back,
            upload.created_at,
            upload.created_by_person_id,
        ),
    )
