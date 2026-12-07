"""People, connections and tag autocomplete. Admin-only; the logic lives in service.py."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Query, Response, status

from connections_api import db
from connections_api.deps import AdminContext, admin_snapshot_tx, admin_tx, current_admin
from connections_api.modules.cards.service import delete_card_objects
from connections_api.modules.people import service
from connections_api.modules.people.schemas import (
    ConnectionIn,
    ConnectionPatch,
    ConnectionRecord,
    CreatePersonResponse,
    NewPersonRequest,
    PersonInput,
    PersonOut,
    TagKind,
    TagOut,
)
from connections_api.shared.idempotency import IdempotencyKey
from connections_api.shared.storage import CardStorage, get_storage

router = APIRouter(tags=["people"])

Admin = Annotated[AdminContext, Depends(current_admin)]
Tx = Annotated[psycopg.Connection[Any], Depends(admin_tx)]
# Reads see one snapshot (REPEATABLE READ): see deps.admin_snapshot_tx.
ReadTx = Annotated[psycopg.Connection[Any], Depends(admin_snapshot_tx)]
Storage = Annotated[CardStorage | None, Depends(get_storage)]


@router.post("/people", response_model=CreatePersonResponse, status_code=status.HTTP_201_CREATED)
def create_person(
    body: NewPersonRequest, admin: Admin, conn: Tx, idempotency_key: IdempotencyKey = None
) -> CreatePersonResponse:
    return service.create_person(conn, admin, body, idempotency_key)


@router.get("/people/{person_id}", response_model=PersonOut)
def get_person(person_id: UUID, _admin: Admin, conn: ReadTx) -> PersonOut:
    return service.get_person_or_404(conn, person_id)


@router.put("/people/{person_id}", response_model=PersonOut)
def update_person(person_id: UUID, body: PersonInput, admin: Admin, conn: Tx) -> PersonOut:
    return service.update_person(conn, admin, person_id, body)


@router.post("/people/{person_id}/confirm", response_model=PersonOut)
def confirm_person(person_id: UUID, _admin: Admin, conn: Tx) -> PersonOut:
    return service.confirm_person(conn, person_id)


@router.delete("/people/{person_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_person(person_id: UUID, admin: Admin, storage: Storage) -> Response:
    """Delete the person, then their card objects.

    Its own transaction rather than `admin_tx`, whose commit happens after the route returns:
    the objects are deleted only once the deletion has committed, so a rolled-back delete never
    loses a card's images. A Storage failure is logged and never undoes the deletion.
    """
    with db.user_tx(admin.claims) as conn:
        prefixes = service.delete_person(conn, admin, person_id)
    delete_card_objects(storage, prefixes)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/connections", response_model=ConnectionRecord, status_code=status.HTTP_201_CREATED)
def create_connection(body: ConnectionIn, admin: Admin, conn: Tx) -> ConnectionRecord:
    return service.create_connection(conn, admin, body)


@router.patch("/connections/{connection_id}", response_model=ConnectionRecord)
def update_connection(
    connection_id: UUID, body: ConnectionPatch, _admin: Admin, conn: Tx
) -> ConnectionRecord:
    return service.update_connection(conn, connection_id, body)


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_connection(connection_id: UUID, _admin: Admin, conn: Tx) -> Response:
    service.delete_connection(conn, connection_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tags", response_model=list[TagOut])
def search_tags(
    kind: TagKind, _admin: Admin, conn: ReadTx, q: Annotated[str, Query(max_length=100)] = ""
) -> list[TagOut]:
    return service.search_tags(conn, kind, q)
