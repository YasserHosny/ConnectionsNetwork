"""The trial cases (spec 9, "Trial cases"): the ground truth the trial grades against.

`cases.yaml` holds the trial vocabulary and the 17 cases. Each case has, per form field, an
expectation (`Expect`) for the form's state after the turn:

- a YAML list: the acceptable values (`kind == "values"`). What a value is depends on the field:
  - text fields: alternatives, any one of which must equal the field after `normalize`;
  - `strength`, `seniority`: alternative enum values;
  - `availableFor`: the exact set of enum values;
  - `industries`: the exact set of industries, each a label or a list of alternative labels;
  - `skills`: the exact set of skills, each a `SkillExpect`;
  - `contacts`, `socialLinks`: the exact set of `{kind, value}` / `{kind, url}` items;
- `{contains: [...]}` (text fields only): the field must contain any one of these after
  `normalize`;
- `{values: [...], or_ask: true}` (fields with a required or important tier name only, see
  `TIER_OF`): correct when the field matches `values`, or when it is empty and the reply asks for
  it. The grader does the reply check;
- `empty`: the field must stay empty;
- `any`: don't care.

A field with no expectation at all is one carried in from `start_from`: the grader's
"overwritten" check covers it.

A follow-up case names the case before it in `start_from`. Its turn starts from that case's
expected end state and declined set, with that case's turn in the history (`history_reply` is the
canned reply for it). `start_state` builds all three.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

import yaml
from connections_api.modules.assistant.contract import apply_changes
from connections_api.modules.assistant.fields import (
    DECLINABLE,
    IMPORTANT,
    REQUIRED,
    ContactItem,
    FormState,
    SocialLinkItem,
)
from connections_api.modules.assistant.prompt import Turn, Vocabulary
from connections_api.modules.assistant.text import normalize
from connections_api.modules.people.schemas import (
    AvailableFor,
    Seniority,
    SkillCategory,
    SkillLevel,
    Strength,
)
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

CASES_PATH = Path(__file__).with_name("cases.yaml")

ExpectKind = Literal["values", "contains", "empty", "any"]
ANY = "any"
EMPTY = "empty"
# Tier names a reply may be checked for (spec 8.4): the required and the important ones.
ASKABLE = (*REQUIRED, *IMPORTANT)
# The tier name of each form field that has one: what a reply asks for when the field is missing.
TIER_OF = {
    "nameAr": "name",
    "nameLatin": "name",
    "strength": "strength",
    "profession": "profession",
    "skills": "skills",
    "contacts": "phone",
}
assert set(TIER_OF.values()) == set(ASKABLE), "every tier name needs its fields"
FIELDS = tuple(name for name in FormState.model_fields if name != "connectedToAdmin")
TEXT_FIELDS = (
    "nameAr",
    "nameLatin",
    "connectionNote",
    "headline",
    "organization",
    "profession",
    "city",
    "country",
    "adminNotes",
)


class CasesError(ValueError):
    """cases.yaml (or a TrialCases built by hand) breaks a rule; the message says where."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SkillExpect(_Strict):
    """One skill the end state must hold.

    `label`: alternatives, compared after `normalize`. `category`: alternatives or "any".
    `level`: the level, `None` for "must be unset", or "any". `existing`: the label is in the
    trial vocabulary (the model should reuse it instead of writing a new skill).
    """

    label: list[str] = Field(min_length=1)
    category: list[SkillCategory] | Literal["any"] = Field(union_mode="left_to_right")
    level: SkillLevel | None | Literal["any"]
    existing: bool


_ITEM_ADAPTERS: dict[str, TypeAdapter[Any]] = {
    **{name: TypeAdapter(list[str]) for name in TEXT_FIELDS},
    "strength": TypeAdapter(list[Strength]),
    "seniority": TypeAdapter(list[Seniority]),
    "availableFor": TypeAdapter(list[AvailableFor]),
    "industries": TypeAdapter(list[str | list[str]]),
    "skills": TypeAdapter(list[SkillExpect]),
    "contacts": TypeAdapter(list[ContactItem]),
    "socialLinks": TypeAdapter(list[SocialLinkItem]),
}
assert set(_ITEM_ADAPTERS) == set(FIELDS), "every form field needs an expectation type"


@dataclass(frozen=True)
class Expect:
    """What one field must look like after the turn. See the module docstring for `values`.

    `or_ask` (only with `kind == "values"`): an empty field also passes when the reply asks for
    it, by the tier name `TIER_OF[field]`.
    """

    kind: ExpectKind
    values: tuple[Any, ...] = ()
    or_ask: bool = False


@dataclass(frozen=True)
class TurnCase:
    id: str
    say: str
    start_from: str | None
    history_reply: str
    expect: dict[str, Expect]
    declined: list[str] = field(default_factory=list)
    reply_asks: list[str] = field(default_factory=list)
    reply_not_asks: list[str] = field(default_factory=list)
    # Text the reply must contain (case-insensitive): a spelling the model guessed, quoted back so
    # the admin can confirm it.
    reply_quotes: list[str] = field(default_factory=list)
    connected_to_admin: bool = True


@dataclass(frozen=True)
class TrialCases:
    vocabulary: Vocabulary
    cases: list[TurnCase]


class _RawCase(_Strict):
    id: str = Field(min_length=1)
    say: str = Field(min_length=1)
    start_from: str | None = None
    history_reply: str = ""
    expect: dict[str, object]
    declined: list[str] = []
    reply_asks: list[str] = []
    reply_not_asks: list[str] = []
    reply_quotes: list[str] = []
    connected_to_admin: bool = True


class _RawFile(_Strict):
    vocabulary: Vocabulary
    cases: list[dict[str, object]]


def _parse_expect(case_id: str, name: str, raw: object) -> Expect:
    where = f"case {case_id}: expect.{name}"
    if raw == EMPTY:
        return Expect(kind="empty")
    if raw == ANY:
        return Expect(kind="any")
    kind: ExpectKind = "values"
    or_ask = False
    if isinstance(raw, Mapping):
        if set(raw) == {"contains"}:
            if name not in TEXT_FIELDS:
                raise CasesError(f"{where}: contains is for text fields only")
            kind, raw = "contains", raw["contains"]
        elif "values" in raw and set(raw) <= {"values", "or_ask"}:
            or_ask = raw.get("or_ask", False)
            if not isinstance(or_ask, bool):
                raise CasesError(f"{where}: or_ask must be true or false")
            if or_ask and name not in TIER_OF:
                raise CasesError(f"{where}: or_ask needs a field with a tier name {list(TIER_OF)}")
            raw = raw["values"]
        else:
            raise CasesError(f"{where}: a mapping is {{contains: [...]}} or {{values, or_ask}}")
    if not isinstance(raw, list) or not raw:
        raise CasesError(f"{where}: expected empty, any, a mapping or a non-empty list")
    try:
        values = _ITEM_ADAPTERS[name].validate_python(raw)
    except ValidationError as e:
        raise CasesError(f"{where}: {e.errors(include_url=False)}") from None
    if name == "industries":
        values = [[v] if isinstance(v, str) else v for v in values]
        if any(not alternatives for alternatives in values):
            raise CasesError(f"{where}: an industry needs at least one label")
    if name in TEXT_FIELDS and any(not v.strip() for v in values):
        raise CasesError(f"{where}: blank alternative")
    return Expect(kind=kind, values=tuple(values), or_ask=or_ask)


def _parse_case(raw: Mapping[str, object], earlier: Mapping[str, TurnCase]) -> TurnCase:
    try:
        c = _RawCase.model_validate(raw)
    except ValidationError as e:
        raise CasesError(f"case {raw.get('id', '?')}: {e.errors(include_url=False)}") from None
    if c.id in earlier:
        raise CasesError(f"case {c.id}: duplicate id")
    if c.start_from is not None and c.start_from not in earlier:
        raise CasesError(f"case {c.id}: start_from {c.start_from!r} is not an earlier case")
    if (c.start_from is None) != (c.history_reply.strip() == ""):
        raise CasesError(f"case {c.id}: history_reply is required with start_from, and only then")
    for key in c.expect:
        if key not in FIELDS:
            raise CasesError(f"case {c.id}: expect key {key!r} is not a form field")
    for list_name, allowed in (
        ("declined", DECLINABLE),
        ("reply_asks", ASKABLE),
        ("reply_not_asks", ASKABLE),
    ):
        bad = [v for v in getattr(c, list_name) if v not in allowed]
        if bad:
            raise CasesError(f"case {c.id}: {list_name} {bad} not among {list(allowed)}")
    if any(not quote.strip() for quote in c.reply_quotes):
        raise CasesError(f"case {c.id}: reply_quotes has a blank entry")
    return TurnCase(
        id=c.id,
        say=c.say,
        start_from=c.start_from,
        history_reply=c.history_reply,
        expect={name: _parse_expect(c.id, name, value) for name, value in c.expect.items()},
        declined=c.declined,
        reply_asks=c.reply_asks,
        reply_not_asks=c.reply_not_asks,
        reply_quotes=c.reply_quotes,
        connected_to_admin=c.connected_to_admin,
    )


def load_cases(path: Path) -> TrialCases:
    """Read and check a cases file. Raises `CasesError` naming the case and field at fault."""
    try:
        doc = _RawFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except ValidationError as e:
        raise CasesError(f"{path}: {e.errors(include_url=False)}") from None
    parsed: dict[str, TurnCase] = {}
    for raw in doc.cases:
        c = _parse_case(raw, parsed)
        parsed[c.id] = c
    return TrialCases(vocabulary=doc.vocabulary, cases=list(parsed.values()))


def by_id(cases: TrialCases, case_id: str) -> TurnCase:
    for c in cases.cases:
        if c.id == case_id:
            return c
    raise CasesError(f"no case with id {case_id!r}")


def _chain(cases: TrialCases, case: TurnCase) -> list[TurnCase]:
    """The cases from the first turn up to and including `case`, following `start_from`."""
    chain = [case]
    while chain[-1].start_from is not None:
        before = by_id(cases, chain[-1].start_from)
        if any(c.id == before.id for c in chain):
            path = " -> ".join([*(c.id for c in chain), before.id])
            raise CasesError(f"circular start_from chain: {path}")
        chain.append(before)
    return chain[::-1]


def _skill(skill: SkillExpect, vocabulary: Vocabulary) -> dict[str, object]:
    label = skill.label[0]
    if skill.category != ANY:
        category = skill.category[0]
    else:
        known = {normalize(s.label): s.category for s in vocabulary.skills}
        category = known.get(normalize(label), SkillCategory.other)
    level = None if skill.level == ANY else skill.level
    return {"label": label, "category": category, "level": level}


def _value(name: str, expect: Expect, vocabulary: Vocabulary) -> object:
    """The field's value in the expected end state: the first alternative of each choice."""
    if name == "skills":
        return [_skill(s, vocabulary) for s in expect.values]
    if name == "industries":
        return [alternatives[0] for alternatives in expect.values]
    if name in ("contacts", "socialLinks"):
        return [item.model_dump(mode="json") for item in expect.values]
    if name == "availableFor":
        return list(expect.values)
    return expect.values[0]


def _apply(form: FormState, case: TurnCase, vocabulary: Vocabulary) -> FormState:
    changes: dict[str, object] = {}
    for name, expect in case.expect.items():
        if expect.kind == EMPTY:
            changes[name] = None
        elif expect.kind in ("values", "contains"):
            changes[name] = _value(name, expect, vocabulary)
        # "any": the start value stands.
    return apply_changes(form, changes)


def end_state(cases: TrialCases, case: TurnCase) -> FormState:
    """The form after `case`'s turn, as its expectations describe it."""
    form, _, _ = start_state(cases, case)
    return _apply(form, case, cases.vocabulary)


def start_state(cases: TrialCases, case: TurnCase) -> tuple[FormState, list[str], list[Turn]]:
    """The form, declined set and history `case`'s turn starts from.

    A first turn starts from an empty form. A follow-up starts from the expected end state of the
    case it names, with that case's declined set and its turn (and the turns before it) in the
    history. Raises `CasesError` on an unknown or circular `start_from`.
    """
    chain = _chain(cases, case)
    form = FormState(connectedToAdmin=case.connected_to_admin)
    history: list[Turn] = []
    for before, after in pairwise(chain):
        form = _apply(form, before, cases.vocabulary)
        history.append(Turn(utterance=before.say, reply=after.history_reply))
    declined = list(chain[-2].declined) if len(chain) > 1 else []
    return form, declined, history


def main(argv: list[str] | None = None) -> int:
    """`--json`: print `[{"id", "say"}]` for record.html (UTF-8, Arabic left as Arabic)."""
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(
        prog="python -m scripts.voice_add_trial.cases",
        description="Print the trial sentences for the recording page.",
    )
    parser.add_argument("--json", action="store_true", required=True, help="print [{id, say}]")
    parser.parse_args(argv)
    listed = [{"id": c.id, "say": c.say} for c in load_cases(CASES_PATH).cases]
    sys.stdout.buffer.write(
        json.dumps(listed, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
