"""Drafting a person from an utterance: build the prompt, ask the gateway, check the answer."""

from __future__ import annotations

from uuid import UUID

from connections_api.modules.assistant.contract import parse_draft
from connections_api.modules.assistant.gateway import GatewayClient
from connections_api.modules.assistant.prompt import (
    OUTPUT_SCHEMA,
    SYSTEM_PROMPT,
    Vocabulary,
    build_context,
    build_messages,
)
from connections_api.modules.assistant.schemas import PersonDraftRequest, PersonDraftResponse

# Never applied from the model: the admin's own to set, and `strength` only means something when the
# person is connected to the admin.
_NEVER_CHANGED = ("connectedToAdmin",)


def draft_person(
    *,
    gateway: GatewayClient,
    vocabulary: Vocabulary,
    admin_person_id: UUID,
    req: PersonDraftRequest,
) -> PersonDraftResponse:
    """One turn. Raises AssistantError when the gateway fails; holds no database connection."""
    result = gateway.complete(
        end_user_id=str(admin_person_id),
        system=SYSTEM_PROMPT,
        context=build_context(vocabulary, req.form, req.declined),
        messages=build_messages(req.history, req.utterance),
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
