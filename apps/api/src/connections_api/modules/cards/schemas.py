"""Request and response shapes of the card routes."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class AttachCardRequest(BaseModel):
    """Save's request: the pending upload card-draft returned (`card_upload_id`)."""

    model_config = ConfigDict(extra="forbid")

    upload_id: UUID


class CardOut(BaseModel):
    id: UUID
    scanned_at: datetime
    has_back: bool
