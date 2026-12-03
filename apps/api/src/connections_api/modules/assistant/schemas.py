"""Shapes the gateway client returns and the status route answers with."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

# Seconds of audio the widget may record: the gateway's max_audio_seconds (60) less one, so the
# recording stops before the gateway's own limit.
MAX_RECORDING_SECONDS = 59


class Budget(BaseModel):
    used_usd: float
    cap_usd: float
    warning: bool


class GatewayStatus(BaseModel):
    available: bool
    speech_mode: Literal["browser", "server"]
    language: str | None
    budget: Budget


class GatewayResult(BaseModel):
    output: object
    budget: Budget


class GatewayTranscript(BaseModel):
    text: str
    budget: Budget


class Speech(BaseModel):
    mode: Literal["browser", "server"]
    language: str | None
    max_seconds: int = MAX_RECORDING_SECONDS


class AssistantUnavailable(BaseModel):
    """The assistant cannot be used and there is nothing else to say about it."""

    available: Literal[False] = False
    reason: Literal["not_configured", "unavailable"]


class AssistantStatus(BaseModel):
    """What the gateway reports. `available` is false when the budget is used up."""

    available: bool
    reason: None = None
    speech: Speech
    budget: Budget
