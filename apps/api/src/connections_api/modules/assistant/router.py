"""The voice-add assistant. Admin only; the gateway client lives in gateway.py."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from connections_api.deps import AdminContext, current_admin
from connections_api.modules.assistant.gateway import AssistantError, GatewayClient, get_gateway
from connections_api.modules.assistant.schemas import (
    AssistantStatus,
    AssistantUnavailable,
    Speech,
)

router = APIRouter(prefix="/assistant", tags=["assistant"])

Admin = Annotated[AdminContext, Depends(current_admin)]
Gateway = Annotated[GatewayClient | None, Depends(get_gateway)]

__all__ = ["get_gateway", "router"]


@router.get("/status", response_model=AssistantStatus | AssistantUnavailable)
def assistant_status(admin: Admin, gateway: Gateway) -> AssistantStatus | AssistantUnavailable:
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
    )
