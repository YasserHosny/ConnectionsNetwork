"""The recording bundle `record.html` saves (spec 9, step 1): browser transcripts plus audio.

`bundle.json` is `{"version": 1, "cases": [{"id", "transcript": str | null,
"audio": {"mime", "data_b64"} | null}]}`. A case with no take has `null` for both. A case id that is
not in the bundle at all counts as missing too; so does a blank transcript (Web Speech heard
nothing). The bundle is the owner's voice: it stays on the owner's machine (gitignored).
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scripts.voice_add_trial.cases import CASES_PATH, load_cases


class BundleError(ValueError):
    """The bundle file breaks the format; the message says where (never quotes a transcript)."""


@dataclass(frozen=True)
class BundleAudio:
    mime: str
    data: bytes


@dataclass(frozen=True)
class BundleItem:
    id: str
    transcript: str | None
    audio: BundleAudio | None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _RawAudio(_Strict):
    mime: str = Field(min_length=1)
    data_b64: str = Field(min_length=1)


class _RawItem(_Strict):
    id: str = Field(min_length=1)
    transcript: str | None
    audio: _RawAudio | None


class _RawBundle(_Strict):
    version: Literal[1]
    cases: list[_RawItem]


def _decode(case_id: str, data_b64: str) -> bytes:
    try:
        data = base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError):
        raise BundleError(f"case {case_id}: audio.data_b64 is not valid base64") from None
    if not data:
        raise BundleError(f"case {case_id}: audio.data_b64 is empty")
    return data


def load_bundle(path: Path, case_ids: Collection[str] | None = None) -> dict[str, BundleItem]:
    """Read and check a bundle; return its items by case id.

    `case_ids` are the ids a bundle may name (default: the ids in `cases.yaml`). Raises
    `BundleError` on a wrong version, an unknown or repeated id, or bad base64.
    """
    known = set(case_ids) if case_ids is not None else {c.id for c in load_cases(CASES_PATH).cases}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BundleError(f"{path}: not readable JSON ({type(e).__name__})") from None
    try:
        doc = _RawBundle.model_validate(raw)
    except ValidationError as e:
        # Only where and why: the input could be a transcript.
        where = [(".".join(map(str, err["loc"])), err["msg"]) for err in e.errors()]
        raise BundleError(f"{path}: {where}") from None

    items: dict[str, BundleItem] = {}
    for item in doc.cases:
        if item.id not in known:
            raise BundleError(f"case {item.id}: not a case in cases.yaml")
        if item.id in items:
            raise BundleError(f"case {item.id}: appears twice")
        transcript = item.transcript if item.transcript and item.transcript.strip() else None
        audio = None
        if item.audio is not None:
            audio = BundleAudio(mime=item.audio.mime, data=_decode(item.id, item.audio.data_b64))
        items[item.id] = BundleItem(id=item.id, transcript=transcript, audio=audio)
    return items
