"""Pending card scans: the `card_upload` rows (migration 20261207000002) and their object keys.

A scan's photos wait in the bucket under `{network_id}/pending/{upload_id}/` until Save attaches
them to a person (modules/cards). Uploads never attached are deleted once 24 hours old by the
next scans in the same network (two a scan, oldest first), together with the card folder of a
Save that claimed one and never finished. Every function runs in the caller's transaction, as
the admin under RLS, so it only ever sees that admin's network.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import psycopg

Side = Literal["front", "back", "thumb"]

# How many expired uploads one scan deletes. The sweep runs before the gateway call, so this
# bounds the Storage calls (at most 4 an upload: list and delete of the pending and the card
# folder) a scan waits for: kept small so a slow Storage still leaves the gateway its time under
# Nginx's 60 s read timeout. Each scan adds one upload and removes up to two, so a backlog drains
# over the following scans; an expired upload is gone once its network has scanned enough.
EXPIRED_BATCH = 2

# A Save that claimed an upload (it is moving the objects to a card folder) is left alone for an
# hour after the claim, so the sweep never deletes objects an attach is still moving. An attach
# takes seconds; a claim older than that is one the API never finished (it stopped mid-way).
_EXPIRED = (
    "created_at < now() - interval '24 hours'"
    " and (claimed_at is null or claimed_at < now() - interval '1 hour')"
)
_CLAIMABLE = "claimed_at is null and created_at >= now() - interval '24 hours'"


@dataclass(frozen=True)
class PendingUpload:
    """A `card_upload` row, as `claim_upload` claimed it."""

    id: UUID
    network_id: UUID
    has_back: bool

    @property
    def sides(self) -> tuple[Side, ...]:
        return ("front", "back", "thumb") if self.has_back else ("front", "thumb")


@dataclass(frozen=True)
class ExpiredUpload:
    """An upload for the sweep: its pending folder goes, and so does `card_prefix` (the card
    folder of a Save that never finished) when it is set. It is None when a person_card names
    that folder: a saved card's objects are never the sweep's."""

    id: UUID
    card_prefix: str | None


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


def expired_uploads(conn: psycopg.Connection[Any], network_id: UUID) -> list[ExpiredUpload]:
    """The oldest of the network's expired uploads (created more than 24 hours ago, and not
    claimed within the hour), at most a batch."""
    rows = conn.execute(
        "select cu.id, case when not exists (select 1 from public.person_card pc"
        "                                    where pc.upload_prefix = cu.card_prefix)"
        "              then cu.card_prefix end"
        f" from public.card_upload cu where cu.network_id = %s and {_EXPIRED}"  # noqa: S608
        " order by cu.created_at limit %s",
        (network_id, EXPIRED_BATCH),
    ).fetchall()
    return [ExpiredUpload(id=row[0], card_prefix=row[1]) for row in rows]


def delete_claimed_upload(conn: psycopg.Connection[Any], upload_id: UUID, card_prefix: str) -> None:
    """Delete the row only while it is still claimed for `card_prefix` (a released or re-claimed
    upload is not this attempt's to delete)."""
    conn.execute(
        "delete from public.card_upload where id = %s and card_prefix = %s",
        (upload_id, card_prefix),
    )


def delete_uploads(conn: psycopg.Connection[Any], ids: Sequence[UUID]) -> None:
    conn.execute("delete from public.card_upload where id = any(%s)", (list(ids),))


def claim_upload(
    conn: psycopg.Connection[Any], upload_id: UUID, card_prefix: str
) -> PendingUpload | None:
    """Mark the upload as being saved into `card_prefix`, or None when it is unknown, expired or
    already claimed (of two Saves of one upload, only one gets it). The row stays, so a Save that
    never finishes is swept with its card folder."""
    row = conn.execute(
        "update public.card_upload set claimed_at = now(), card_prefix = %s"
        f" where id = %s and {_CLAIMABLE}"  # noqa: S608
        " returning id, network_id, has_back",
        (card_prefix, upload_id),
    ).fetchone()
    return None if row is None else PendingUpload(*row)


def release_upload(conn: psycopg.Connection[Any], upload_id: UUID, card_prefix: str) -> bool:
    """Undo the claim for `card_prefix` once its objects are back in pending: the upload can be
    saved again. False when the row is no longer claimed for that folder (saved or swept)."""
    row = conn.execute(
        "update public.card_upload set claimed_at = null, card_prefix = null"
        " where id = %s and card_prefix = %s returning id",
        (upload_id, card_prefix),
    ).fetchone()
    return row is not None


def finish_upload(conn: psycopg.Connection[Any], upload_id: UUID, card_prefix: str) -> bool:
    """Delete the claimed row, in the transaction that inserts its person_card. False when the
    row is gone (the sweep took it), so the caller inserts nothing."""
    row = conn.execute(
        "delete from public.card_upload where id = %s and card_prefix = %s returning id",
        (upload_id, card_prefix),
    ).fetchone()
    return row is not None
