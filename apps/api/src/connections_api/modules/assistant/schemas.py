"""Shapes the gateway client returns and the status route answers with."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)

from connections_api.modules.assistant.fields import DECLINABLE, FormState, drop_invalid_items
from connections_api.modules.assistant.prompt import MAX_TURNS, Turn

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
    cards: Literal[False] = False


class AssistantStatus(BaseModel):
    """What the gateway reports. `available` is false when the budget is used up. `cards` is
    whether card scan can be offered: the assistant is available and card storage is set up
    (SUPABASE_STORAGE_KEY); voice add depends on `available` alone."""

    available: bool
    reason: None = None
    speech: Speech
    budget: Budget
    cards: bool = False


# --- person-draft (spec 8.2) -------------------------------------------------------------------

UTTERANCE_MAX = 2000
REPLY_MAX = 500


def _declinable(name: str) -> str:
    if name not in DECLINABLE:
        raise ValueError("not a field that can be declined")
    return name


Declinable = Annotated[str, AfterValidator(_declinable)]
Utterance = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=UTTERANCE_MAX)
]


class HistoryTurn(Turn):
    """An earlier exchange, with the size limits the route enforces."""

    utterance: Annotated[str, Field(min_length=1, max_length=UTTERANCE_MAX)]
    reply: Annotated[str, Field(max_length=REPLY_MAX)]


class PersonDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    utterance: Utterance
    # Invalid list rows are dropped before the form is checked (fields.drop_invalid_items).
    form: Annotated[FormState, BeforeValidator(drop_invalid_items)]
    history: Annotated[list[HistoryTurn], Field(max_length=MAX_TURNS)] = []
    declined: list[Declinable] = []


class PersonDraftResponse(BaseModel):
    """`changes` is parse_draft's: validated, JSON-ready values; `None` means clear the field."""

    changes: dict[str, object]
    reply: str
    declined: list[str]
    new_skills: list[str]
    budget: Budget
    # For the route's log line only: never part of the answer.
    dropped_count: int = Field(default=0, exclude=True)


# --- card-draft (card-scan plan, Task 6) -------------------------------------------------------


class CardDraftRequest(BaseModel):
    """The JSON `payload` part of a card-draft upload: person-draft's request without an
    utterance (the card takes its place), plus the mode. `add` on Add person, `update` on a
    person's page."""

    model_config = ConfigDict(extra="forbid")

    form: Annotated[FormState, BeforeValidator(drop_invalid_items)]
    history: Annotated[list[HistoryTurn], Field(max_length=MAX_TURNS)] = []
    declined: list[Declinable] = []
    mode: Literal["add", "update"]


class CardDraftResponse(PersonDraftResponse):
    """A person-draft answer plus the pending upload that holds the photos until Save."""

    card_upload_id: UUID


class TranscribeResponse(BaseModel):
    text: str
    budget: Budget
