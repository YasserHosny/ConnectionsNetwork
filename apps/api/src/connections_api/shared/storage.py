"""The private card-image bucket, through the Supabase Storage REST API.

One shared httpx.Client (connections are reused), a 20 s timeout and no retries. The key is the
service-role key, held by the API alone: the rows are gated by RLS and the API builds object keys
from row data only (`{network_id}/{person_id}/{card_id}/{front|back|thumb}.jpg`, a pending scan
under `{network_id}/pending/{upload_id}/`). No browser is ever handed a key or a signed URL.

Every failure is a StorageError whose message is the operation and an HTTP status or an exception
class name: never the key, a URL, an object key or any text of a Storage response.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from fastapi import Depends

from connections_api.config import Settings, get_settings

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 20.0
# The list endpoint's page size, and a bound on how many folder levels delete_prefix will walk.
_PAGE_SIZE = 100
_MAX_DEPTH = 4


class StorageError(Exception):
    """A Storage call failed. The message is safe to log and to show: it holds no secret."""

    def __init__(self, operation: str, detail: str) -> None:
        self.operation = operation
        self.detail = detail
        super().__init__(f"card storage {operation} failed: {detail}")


class CardStorage:
    def __init__(
        self,
        base_url: str,
        key: str,
        bucket: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._bucket = bucket
        self._client = httpx.Client(
            base_url=f"{base_url.rstrip('/')}/storage/v1",
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            headers={"Authorization": f"Bearer {key}", "apikey": key},
        )

    def put(self, key: str, data: bytes, content_type: str) -> None:
        """Store an object, replacing one already at the key."""
        _check_key("put", key)
        self._send(
            "put",
            "POST",
            f"/object/{self._bucket}/{_path(key)}",
            content=data,
            headers={"Content-Type": content_type, "x-upsert": "true"},
        )

    def get(self, key: str) -> bytes | None:
        """The object's bytes, or None when there is no object at the key."""
        _check_key("get", key)
        response = self._send(
            "get",
            "GET",
            f"/object/authenticated/{self._bucket}/{_path(key)}",
            allow_missing=True,
        )
        return None if response is None else response.content

    def move(self, src: str, dst: str, *, missing_ok: bool = False) -> bool:
        """Move an object. True once moved; with `missing_ok`, False when there is no object at
        `src` (otherwise that is a StorageError like any other failure)."""
        _check_key("move", src)
        _check_key("move", dst)
        response = self._send(
            "move",
            "POST",
            "/object/move",
            json={"bucketId": self._bucket, "sourceKey": src, "destinationKey": dst},
            allow_missing=missing_ok,
        )
        return response is not None

    def delete_prefix(self, prefix: str) -> None:
        """Delete everything under the folder `prefix`, at any depth.

        `prefix` names a folder (`{network_id}/{person_id}/{card_id}`; a trailing "/" is fine),
        never part of a name, and never empty: that would be the whole bucket. Storage matches
        the list prefix with SQL LIKE, so "%" and "_" are refused too.
        """
        folder = prefix.removesuffix("/")
        _check_key("delete", folder)
        if "%" in folder or "_" in folder:
            raise StorageError("delete", "invalid prefix")
        keys = self._list_all(folder, 0)
        # Chunked so one request never carries an unbounded body.
        for start in range(0, len(keys), _PAGE_SIZE):
            self._send(
                "delete",
                "DELETE",
                f"/object/{self._bucket}",
                json={"prefixes": keys[start : start + _PAGE_SIZE]},
            )

    def _list_all(self, folder: str, depth: int) -> list[str]:
        if depth > _MAX_DEPTH:
            raise StorageError("list", "folders nested too deep")
        keys: list[str] = []
        offset = 0
        while True:
            response = self._send(
                "list",
                "POST",
                f"/object/list/{self._bucket}",
                json={
                    "prefix": folder,
                    "limit": _PAGE_SIZE,
                    "offset": offset,
                    "sortBy": {"column": "name", "order": "asc"},
                },
            )
            assert response is not None
            entries = _entries(response)
            for entry in entries:
                name = entry["name"]
                full = f"{folder}/{name}" if folder else name
                # A folder has no id; an object does.
                if entry.get("id") is None:
                    keys.extend(self._list_all(full, depth + 1))
                else:
                    keys.append(full)
            if len(entries) < _PAGE_SIZE:
                return keys
            offset += _PAGE_SIZE

    def _send(
        self,
        operation: str,
        method: str,
        path: str,
        *,
        content: bytes | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        allow_missing: bool = False,
    ) -> httpx.Response | None:
        try:
            response = self._client.request(
                method, path, content=content, json=json, headers=headers
            )
        except httpx.HTTPError as exc:
            # The exception's text can quote the request, headers included: class name only,
            # and no chained cause.
            logger.warning("card storage %s failed: %s", operation, type(exc).__name__)
            raise StorageError(operation, type(exc).__name__) from None
        if response.is_success:
            return response
        if allow_missing and _is_missing(response):
            return None
        logger.warning(
            "card storage %s refused", operation, extra={"storage_status": response.status_code}
        )
        raise StorageError(operation, f"status {response.status_code}") from None


def _check_key(operation: str, key: str) -> None:
    """Refuse a key that httpx or Storage would read as another path: it would leave the bucket
    route while still carrying the service-role key. Keys are built from ids, so none of these
    is legitimate."""
    if not key or any(segment in ("", ".", "..") for segment in key.split("/")):
        raise StorageError(operation, "invalid key")
    if "\\" in key or any(ord(char) < 32 for char in key):
        raise StorageError(operation, "invalid key")


def _path(key: str) -> str:
    return quote(key, safe="/")


def _is_missing(response: httpx.Response) -> bool:
    if response.status_code == 404:
        return True
    # Older Storage releases answer a missing object with 400 and statusCode "404" in the body.
    if response.status_code == 400:
        try:
            body = response.json()
        except ValueError:
            return False
        return isinstance(body, dict) and str(body.get("statusCode")) == "404"
    return False


def _entries(response: httpx.Response) -> list[dict[str, Any]]:
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, list) or not all(
        isinstance(e, dict) and isinstance(e.get("name"), str) for e in body
    ):
        raise StorageError("list", "unexpected body")
    return body


@lru_cache(maxsize=4)
def _storage_for(url: str, key: str, bucket: str) -> CardStorage:
    return CardStorage(url, key, bucket)


def get_storage(settings: Annotated[Settings, Depends(get_settings)]) -> CardStorage | None:
    """The process's storage client, or None when SUPABASE_STORAGE_KEY is unset.

    Built once per (url, key, bucket), so connections are reused. Card routes answer 503
    `cards_not_configured` on None. Tests override this dependency.
    """
    if settings.supabase_storage_key is None:
        return None
    return _storage_for(
        settings.supabase_url,
        settings.supabase_storage_key.get_secret_value(),
        settings.card_bucket,
    )
