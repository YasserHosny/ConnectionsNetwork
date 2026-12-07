"""A person's cards. Admin only (current_admin, and RLS on every query); logic in service.py.

Plain `def` routes, run in the threadpool: the Storage client is synchronous. Card images are
for the network's admins alone: never members (not even the person after claiming), contributor
links or exports, and never a public or signed URL. An image is served as bytes with
`Cache-Control: no-store`.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Response, status

from connections_api.deps import AdminContext, admin_snapshot_tx, current_admin
from connections_api.modules.assistant.card_uploads import Side
from connections_api.modules.cards import service
from connections_api.modules.cards.schemas import AttachCardRequest, CardOut
from connections_api.shared.no_store import NO_STORE
from connections_api.shared.storage import CardStorage, get_storage

router = APIRouter(prefix="/people/{person_id}/cards", tags=["cards"])

Admin = Annotated[AdminContext, Depends(current_admin)]
ReadTx = Annotated[psycopg.Connection[Any], Depends(admin_snapshot_tx)]
Storage = Annotated[CardStorage | None, Depends(get_storage)]

JPEG = "image/jpeg"


@router.post("", response_model=CardOut, status_code=status.HTTP_201_CREATED)
def attach_card(
    person_id: UUID, body: AttachCardRequest, admin: Admin, storage: Storage
) -> CardOut:
    return service.attach_card(admin, service.require_storage(storage), person_id, body.upload_id)


@router.get("", response_model=list[CardOut])
def list_cards(person_id: UUID, _admin: Admin, conn: ReadTx) -> list[CardOut]:
    return service.list_cards(conn, person_id)


@router.get("/{card_id}/{side}", response_class=Response)
def card_image(
    person_id: UUID, card_id: UUID, side: Side, admin: Admin, storage: Storage
) -> Response:
    data = service.read_image(admin, service.require_storage(storage), person_id, card_id, side)
    return Response(content=data, media_type=JPEG, headers={"Cache-Control": NO_STORE})
