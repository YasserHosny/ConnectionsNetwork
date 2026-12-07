"""Drafting a person from an utterance or a card: build the prompt, ask the gateway, check the
answer. Nothing here holds a database connection or touches the bucket."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from connections_api.modules.assistant.card_prompt import (
    CARD_SYSTEM_PROMPT,
    CardImage,
    CardMode,
    build_card_message,
)
from connections_api.modules.assistant.contract import parse_draft
from connections_api.modules.assistant.fields import FormState
from connections_api.modules.assistant.gateway import GatewayClient, input_too_large
from connections_api.modules.assistant.prompt import (
    MAX_TURNS,
    OUTPUT_SCHEMA,
    SYSTEM_PROMPT,
    Turn,
    Vocabulary,
    build_context,
    build_history,
    build_messages,
)
from connections_api.modules.assistant.schemas import (
    CardDraftRequest,
    CardDraftResponse,
    PersonDraftRequest,
    PersonDraftResponse,
)
from connections_api.modules.assistant.text import normalize
from connections_api.modules.people.schemas import LongText, Strength

# Never applied from the model: the admin's own to set, and `strength` only means something when the
# person is connected to the admin.
_NEVER_CHANGED = ("connectedToAdmin",)

# The most text one turn sends the gateway, counted as the gateway counts it against person_add's
# max_input_chars (60 000 in its config): len() of the system prompt, the context and every
# message. Kept below that cap, so a turn the API sends is never refused for its size.
INPUT_CHAR_BUDGET = 55_000


# The card scan's use case at the gateway (max_images 2; the same max_input_chars as person_add,
# so INPUT_CHAR_BUDGET holds for it too).
CARD_USE_CASE = "person_scan"


def _text_chars(messages: Sequence[dict[str, Any]]) -> int:
    """The characters the gateway counts in messages: string contents and text blocks, never an
    image (an image counts as tokens, not characters)."""
    total = 0
    for message in messages:
        content = message["content"]
        if isinstance(content, str):
            total += len(content)
        else:
            total += sum(len(b["text"]) for b in content if b.get("type") == "text")
    return total


def _fit(
    fixed: int,
    history: Sequence[Turn],
    build: Callable[[Sequence[Turn]], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """`build(turns)`, with the oldest turns left out until the whole turn fits the budget.

    Whole turns go, so the conversation still starts with the admin. Raises 413
    `assistant_input_too_large` when even the newest message alone does not fit.
    """
    recent = list(history[-MAX_TURNS:])
    for start in range(len(recent) + 1):
        messages = build(recent[start:])
        if fixed + _text_chars(messages) <= INPUT_CHAR_BUDGET:
            return messages
    raise input_too_large()


def _fit_messages(
    system: str, context: str, history: Sequence[Turn], utterance: str
) -> list[dict[str, Any]]:
    return _fit(len(system) + len(context), history, lambda t: build_messages(t, utterance))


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


# --- card-draft ---------------------------------------------------------------------------------

_NOTES = TypeAdapter(LongText)


def _list_key(name: str, item: object) -> object:
    """What makes two items of a list field the same item."""
    if isinstance(item, str):
        return normalize(item)  # industries
    assert isinstance(item, dict)
    if name == "contacts":
        return (item["kind"], item["value"])
    if name == "socialLinks":
        return item["url"]
    return normalize(item["label"])  # skills


def _union(name: str, existing: list[object], returned: list[object]) -> list[object]:
    """The admin's items in their order (the draft's version where it has the same item), then
    the draft's new ones: an update scan adds, it never removes."""
    by_key = {_list_key(name, item): item for item in returned}
    kept = [by_key.get(_list_key(name, item), item) for item in existing]
    old_keys = {_list_key(name, item) for item in existing}
    return kept + [item for item in returned if _list_key(name, item) not in old_keys]


def _merge_notes(old: str, returned: str) -> str:
    """The admin's notes, verbatim, with the returned block after them.

    The prompt asks for the old notes followed by the new block. When the returned value does
    not start with the old notes exactly, the lines it shares with them at its start are cut
    and everything after is appended, so nothing the admin wrote is lost (a changed line may
    then appear twice).
    """
    if returned.startswith(old):
        return returned
    shared = len(os.path.commonprefix([old, returned]))
    block = returned[returned.rfind("\n", 0, shared) + 1 :].strip()
    return f"{old}\n\n{block}" if block else old


def _guard_card_changes(
    changes: dict[str, object], form: FormState, mode: CardMode
) -> tuple[dict[str, object], int]:
    """What a card scan may change, whatever the model returned. Returns the changes and how many
    fields were dropped for being invalid once merged.

    - Admin notes are never lost: see `_merge_notes`; a scan never clears them.
    - Update mode: a scan fills or replaces, never removes (spec 4.1): no field is cleared, list
      fields keep every existing item, a blank text is dropped, and strength and the connection
      note are never changed.
    - Add mode: the admin's strength stands; otherwise it is the draft's, or `just_met`.
    - Strength is never set for a person connected to someone other than the admin.
    """
    if mode == "update":  # a cleared or blank value would erase what is saved
        changes = {
            k: v
            for k, v in changes.items()
            if v is not None and not (isinstance(v, str) and not v.strip())
        }
    else:
        changes = dict(changes)
    dropped = 0
    if form.adminNotes and "adminNotes" in changes:
        returned = changes["adminNotes"]
        merged = _merge_notes(form.adminNotes, returned) if isinstance(returned, str) else ""
        if not merged or merged == form.adminNotes:
            del changes["adminNotes"]
        else:
            try:
                changes["adminNotes"] = _NOTES.validate_python(merged)
            except ValidationError:  # over the limit once merged: kept as it was, not cut
                del changes["adminNotes"]
                dropped += 1

    if mode == "update":
        changes.pop("strength", None)
        changes.pop("connectionNote", None)
        for name in ("contacts", "socialLinks", "skills", "industries"):
            if name not in changes:
                continue
            existing = [
                item if isinstance(item, str) else item.model_dump(mode="json")
                for item in getattr(form, name)
            ]
            returned = changes[name]
            merged = _union(name, existing, returned if isinstance(returned, list) else [])
            if merged == existing:
                del changes[name]
            else:
                changes[name] = merged
    elif form.strength is not None:
        changes.pop("strength", None)  # a scan never overwrites the admin's choice
    elif changes.get("strength") is None:
        changes["strength"] = Strength.just_met.value

    if not form.connectedToAdmin:
        changes.pop("strength", None)
    return changes, dropped


def draft_card(
    *,
    gateway: GatewayClient,
    vocabulary: Vocabulary,
    admin_person_id: UUID,
    req: CardDraftRequest,
    images: list[CardImage],
    today: date,
    upload_id: UUID,
) -> CardDraftResponse:
    """One card scan: the history turns, then the card (no utterance), through person_scan.

    Raises AssistantError when the gateway fails or the turn is too large to send; holds no
    database connection.
    """
    context = build_context(vocabulary, req.form, req.declined)
    card = build_card_message(images, req.mode, today)
    result = gateway.complete(
        end_user_id=str(admin_person_id),
        system=CARD_SYSTEM_PROMPT,
        context=context,
        messages=_fit(
            len(CARD_SYSTEM_PROMPT) + len(context),
            req.history,
            lambda turns: [*build_history(turns), card],
        ),
        output_schema=OUTPUT_SCHEMA,
        use_case=CARD_USE_CASE,
    )
    draft = parse_draft(result.output, vocabulary)
    changes = {k: v for k, v in draft.changes.items() if k not in _NEVER_CHANGED}
    changes, dropped = _guard_card_changes(changes, req.form, req.mode)
    return CardDraftResponse(
        changes=changes,
        reply=draft.reply,
        declined=draft.declined,
        new_skills=draft.new_skills,
        budget=result.budget,
        dropped_count=len(draft.dropped) + dropped,
        card_upload_id=upload_id,
    )
