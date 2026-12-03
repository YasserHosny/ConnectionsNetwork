"""Drafting a person from an utterance: build the prompt, ask the gateway, check the answer."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from connections_api.modules.assistant.contract import parse_draft
from connections_api.modules.assistant.gateway import GatewayClient, input_too_large
from connections_api.modules.assistant.prompt import (
    MAX_TURNS,
    OUTPUT_SCHEMA,
    SYSTEM_PROMPT,
    Turn,
    Vocabulary,
    build_context,
    build_messages,
)
from connections_api.modules.assistant.schemas import PersonDraftRequest, PersonDraftResponse

# Never applied from the model: the admin's own to set, and `strength` only means something when the
# person is connected to the admin.
_NEVER_CHANGED = ("connectedToAdmin",)

# The most text one turn sends the gateway, counted as the gateway counts it against person_add's
# max_input_chars (60 000 in its config): len() of the system prompt, the context and every
# message. Kept below that cap, so a turn the API sends is never refused for its size.
INPUT_CHAR_BUDGET = 55_000


def _fit_messages(
    system: str, context: str, history: Sequence[Turn], utterance: str
) -> list[dict[str, str]]:
    """The messages, with the oldest turns left out until the whole turn fits the budget.

    Whole turns go, so the conversation still starts with the admin. Raises 413
    `assistant_input_too_large` when even the utterance alone does not fit.
    """
    fixed = len(system) + len(context)
    recent = list(history[-MAX_TURNS:])
    for start in range(len(recent) + 1):
        messages = build_messages(recent[start:], utterance)
        if fixed + sum(len(m["content"]) for m in messages) <= INPUT_CHAR_BUDGET:
            return messages
    raise input_too_large()


def draft_person(
    *,
    gateway: GatewayClient,
    vocabulary: Vocabulary,
    admin_person_id: UUID,
    req: PersonDraftRequest,
) -> PersonDraftResponse:
    """One turn. Raises AssistantError when the gateway fails or the turn is too large to send;
    holds no database connection."""
    context = build_context(vocabulary, req.form, req.declined)
    result = gateway.complete(
        end_user_id=str(admin_person_id),
        system=SYSTEM_PROMPT,
        context=context,
        messages=_fit_messages(SYSTEM_PROMPT, context, req.history, req.utterance),
        output_schema=OUTPUT_SCHEMA,
    )
    draft = parse_draft(result.output, vocabulary)
    changes = {k: v for k, v in draft.changes.items() if k not in _NEVER_CHANGED}
    if not req.form.connectedToAdmin:
        # The prompt says never to set it; the server makes sure (Review Focus 4).
        changes.pop("strength", None)
    return PersonDraftResponse(
        changes=changes,
        reply=draft.reply,
        declined=draft.declined,
        new_skills=draft.new_skills,
        budget=result.budget,
        dropped_count=len(draft.dropped),
    )
