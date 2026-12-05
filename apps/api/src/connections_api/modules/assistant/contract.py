"""Reading the model's voice-add output and applying it to a form (spec 8.3).

`parse_draft` turns whatever the model returned into a `Draft` and never raises: anything invalid is
dropped and reported by field name, never by value (a value may be personal data).

Validation is per field, against the type and limits of that `FormState` field (which come from
people/schemas.py). The value kept is the validated (possibly rewritten) one, and it is validated
again, so whatever `parse_draft` keeps always fits the form. A list field is all-or-nothing: it is
kept only when every item is valid, otherwise the whole field is dropped. `connectedToAdmin` is the
user's to set, so it counts as an unknown field here.

The model sends every field (see prompt.OUTPUT_SCHEMA): null or [] for one it does not change, and
the names of the fields it removes in `cleared`. `Draft.changes` holds only what changes, with
`None` meaning "clear". A field the model sent a value for is never cleared, even when that value
is dropped: the form keeps what it has rather than lose it to a rejected replacement.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import TypeAdapter

from connections_api.modules.assistant.fields import DECLINABLE, FormState
from connections_api.modules.assistant.prompt import Vocabulary
from connections_api.modules.assistant.text import normalize

REPLY_MAX = 500
ROOT = "<root>"
_NOT_CHANGEABLE = frozenset({"connectedToAdmin"})


def _adapter(name: str) -> TypeAdapter[Any]:
    info = FormState.model_fields[name]
    if not info.metadata:
        return TypeAdapter(info.annotation)
    return TypeAdapter(Annotated[info.annotation, *info.metadata])


_ADAPTERS: dict[str, TypeAdapter[Any]] = {
    name: _adapter(name) for name in FormState.model_fields if name not in _NOT_CHANGEABLE
}


@dataclass
class Draft:
    """What the model said, checked. `dropped` holds field names only, never values."""

    changes: dict[str, object] = field(default_factory=dict)
    reply: str = ""
    declined: list[str] = field(default_factory=list)
    new_skills: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


def _skill_index(vocabulary: Vocabulary) -> dict[str, tuple[str, str]]:
    """Normalised label or alias -> (canonical label, category). The first claim on a name wins."""
    index: dict[str, tuple[str, str]] = {}
    for skill in vocabulary.skills:
        entry = (skill.label, skill.category.value)
        for name in (skill.label, *skill.aliases):
            index.setdefault(normalize(name), entry)
    return index


def _resolve_skills(
    skills: list[dict[str, Any]], vocabulary: Vocabulary
) -> tuple[list[dict[str, Any]], list[str]]:
    """Canonical label and category for known skills; duplicates collapse to the first."""
    index = _skill_index(vocabulary)
    resolved: list[dict[str, Any]] = []
    new: list[str] = []
    seen: set[str] = set()
    for skill in skills:
        match = index.get(normalize(skill["label"]))
        item = {**skill, "label": match[0], "category": match[1]} if match else skill
        key = normalize(item["label"])
        if key in seen:
            continue
        seen.add(key)
        resolved.append(item)
        if match is None:
            new.append(item["label"])
    return resolved, new


def _parse_changes(
    raw: Mapping[str, object], vocabulary: Vocabulary
) -> tuple[dict[str, object], list[str], list[str]]:
    changes: dict[str, object] = {}
    new_skills: list[str] = []
    dropped: list[str] = []
    for name, value in raw.items():
        adapter = _ADAPTERS.get(name) if isinstance(name, str) else None
        if adapter is None:
            dropped.append(str(name))
            continue
        if value is None or value == []:  # unchanged
            continue
        new: list[str] = []
        try:
            checked = adapter.dump_python(adapter.validate_python(value), mode="json")
            if name == "skills":
                checked, new = _resolve_skills(checked, vocabulary)
            # Validation can rewrite a value (a bare host gets "https://" in front), so the value
            # kept must pass again: a 500-character bare link is 508 once rewritten.
            adapter.validate_python(checked)
        except (ValueError, TypeError):
            dropped.append(name)
            continue
        changes[name] = checked
        if name == "skills":
            new_skills = new
    return changes, new_skills, dropped


def _parse_cleared(
    raw: list[object], changes: dict[str, object], supplied: Collection[str]
) -> list[str]:
    """A `None` for each cleared field the model sent no value for; returns the names dropped."""
    dropped: list[str] = []
    for name in raw:
        if not isinstance(name, str):
            label = "cleared"  # not a field name, and str() of it could carry a value
        elif name in _ADAPTERS:
            if name not in supplied:
                changes[name] = None
            continue
        else:
            label = name
        if label not in dropped:
            dropped.append(label)
    return dropped


def parse_draft(output: object, vocabulary: Vocabulary) -> Draft:
    """Check the model's `{changes, cleared, reply, declined}`. Never raises on JSON-like input."""
    if not isinstance(output, Mapping):
        return Draft(dropped=[ROOT])
    draft = Draft()

    raw_changes = output.get("changes")
    supplied: set[str] = set()
    if isinstance(raw_changes, Mapping):
        supplied = {
            name for name, value in raw_changes.items() if value is not None and value != []
        }
        draft.changes, draft.new_skills, draft.dropped = _parse_changes(raw_changes, vocabulary)
    else:
        draft.dropped.append("changes")

    cleared = output.get("cleared", [])
    if isinstance(cleared, list):
        draft.dropped += _parse_cleared(cleared, draft.changes, supplied)
    else:
        draft.dropped.append("cleared")

    reply = output.get("reply")
    if isinstance(reply, str):
        draft.reply = reply.strip()[:REPLY_MAX].strip()
    else:
        draft.dropped.append("reply")

    declined = output.get("declined")
    if isinstance(declined, list):
        draft.declined = list(
            dict.fromkeys(d for d in declined if isinstance(d, str) and d in DECLINABLE)
        )
    else:
        draft.dropped.append("declined")
    return draft


def apply_changes(form: FormState, changes: Mapping[str, object]) -> FormState:
    """A new form with `changes` applied: None resets a field to its default, a list replaces it.

    Names that are not changeable fields (including `connectedToAdmin`) are ignored. Values are
    revalidated, so changes that did not come from `parse_draft` can raise a ValidationError.
    """
    data = form.model_dump()
    for name, value in changes.items():
        if name not in _ADAPTERS:
            continue
        if value is None:
            value = FormState.model_fields[name].get_default(call_default_factory=True)
        data[name] = value
    return FormState.model_validate(data)
