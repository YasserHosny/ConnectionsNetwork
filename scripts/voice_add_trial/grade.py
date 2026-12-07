"""Grading one model answer against a trial case (spec 9, step 4). No LLM judge.

The end state is `apply_changes(start, draft.changes)`.

Field accuracy counts positive items only, so doing nothing earns nothing:
- every field whose `Expect` is `values` or `contains` (with or without `or_ask`) is one item;
- `declined` is one item (the exact set) only when the case's expected set or the turn's starting
  declined set is non-empty; when both are empty, declining anything is `invented` ("declined");
- `empty` expectations are not items: they are graded only through `invented`; `any` is ignored.
Required accuracy follows the same rule: the name (nameAr / nameLatin together) is ONE item, there
when either has a positive expectation and correct when every name field with a non-any
expectation is right; strength is one item when it has a positive expectation.

How each kind of expectation matches is described in `cases.py`; the list fields are exact sets
(after dropping duplicates): every expected item matched by exactly one end-state item, and
nothing left over.

Two counts matter most (spec 9.4):
- invented: a field the case expects empty that the end state fills (or "declined", when nothing
  was or should be declined and the draft declines something);
- overwritten: a field that had a value at the start, has no expectation in this turn's case (the
  utterance did not touch it), and changed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from connections_api.modules.assistant.contract import Draft, apply_changes
from connections_api.modules.assistant.fields import (
    ContactItem,
    FormState,
    SkillItem,
    SocialLinkItem,
)
from connections_api.modules.assistant.prompt import Vocabulary
from connections_api.modules.assistant.text import normalize
from connections_api.modules.people.schemas import ContactKind

from scripts.voice_add_trial.cases import (
    ANY,
    ASKABLE,
    EMPTY,
    FIELDS,
    TEXT_FIELDS,
    TIER_OF,
    Expect,
    SkillExpect,
    TurnCase,
)

DECLINED = "declined"
NAME_FIELDS = tuple(name for name, tier in TIER_OF.items() if tier == "name")
POSITIVE = ("values", "contains")
# The phone rule covers phone and whatsapp, the email rule email; a new kind needs its own rule.
assert set(ContactKind) == {ContactKind.phone, ContactKind.whatsapp, ContactKind.email}

# What a reply says when it asks for a tier name, in Egyptian Arabic and English. A keyword counts
# only inside a question: a sentence ending in "؟" or "?" (sentences end at . ! ؟ ? or a newline),
# so a confirmation ("سجلت إن علاقتكم قوية.") is not an ask. Matched as substrings of the
# normalised question, padded with a space at each end, so a keyword with a leading space (" work")
# only matches at the start of a word ("network" does not ask for a job), and a trailing space
# (" just met ") only at the end of one; punctuation counts as a space ("just met?").
# A word that asks for nothing by itself stays out: "تعرف" ("do you know": "تعرف رقمه؟" asks for
# the phone) and "contact" (a way to reach them, or how they met).
_RAW_ASK_KEYWORDS: dict[str, tuple[str, ...]] = {
    "name": ("اسم", "اسمه", "اسمها", "name"),
    "strength": (
        "علاقت",  # علاقتك / علاقتكم
        "علاقة",
        "قوية",
        "ضعيفة",
        "عابرة",  # the fourth choice: just met
        "معرفة",
        " قريب",  # قريب / قريبة / قريبين, not تقريبا
        "strength",
        "relationship",
        "strong",
        "weak",
        " just met ",  # the whole phrase, not "just metal"
        " close",  # not "disclose"
        "how well",
    ),
    "profession": (
        "بيشتغل",
        "بتشتغل",
        "شغلته",
        "شغلتها",
        "وظيفت",
        "وظيفة",
        "مهنت",
        "مهنة",
        "profession",
        "occupation",
        " job",
        " work",
        "for a living",
    ),
    "skills": (
        "مهارات",
        "مهارة",
        "مهارت",
        "شاطر",
        "خبرة",
        "خبرات",
        "خبرت",
        "skill",
        "good at",
        "expertise",
    ),
    "phone": (
        "رقم",
        "تليفون",
        "تلفون",
        "نمرة",
        "نمرت",  # نمرته / نمرتها
        "موبايل",
        "واتساب",
        "phone",
        "number",
        "whatsapp",
    ),
}
assert set(_RAW_ASK_KEYWORDS) == set(ASKABLE), "every askable tier name needs keywords"


def _keyword(word: str) -> str:
    """A keyword normalised like the reply, keeping a leading and a trailing space (word edges)."""
    return (
        (" " if word.startswith(" ") else "")
        + normalize(word)
        + (" " if word.endswith(" ") else "")
    )


# Normalised once; the keyword lists above stay readable.
ASK_KEYWORDS: dict[str, tuple[str, ...]] = {
    name: tuple(dict.fromkeys(_keyword(w) for w in words))
    for name, words in _RAW_ASK_KEYWORDS.items()
}


@dataclass(frozen=True)
class TurnGrade:
    """The grade of one model answer for one case (positive items only; see the module docstring).

    `wrong` names the graded items that failed: field names, and "declined".
    """

    case_id: str
    fields_total: int
    fields_correct: int
    required_total: int
    required_correct: int
    invented: list[str]
    overwritten: list[str]
    new_skill_when_existing: list[str]
    reply_ok: bool
    dropped: list[str]
    wrong: list[str] = field(default_factory=list)
    # Why `reply_ok` is false, by tier name only: asks the reply missed, and asks it made wrongly.
    reply_not_asked: list[str] = field(default_factory=list)
    reply_asked_wrongly: list[str] = field(default_factory=list)
    # The reply left out a spelling the case expects it to quote back (reply_quotes).
    reply_not_quoted: bool = False


# --- comparing single values ----------------------------------------------------------------------

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://")


def _local_number(value: str) -> str:
    """Digits only, with Egypt's country code (+20, 0020, or 20 on a 12-digit number) as 0."""
    text = value.translate(_DIGITS).strip()
    digits = "".join(c for c in text if "0" <= c <= "9")
    if digits.startswith("0020"):
        return "0" + digits[4:]
    if digits.startswith("20") and (text.startswith("+") or len(digits) == 12):
        return "0" + digits[2:]
    return digits


def same_phone(a: str, b: str) -> bool:
    """The same phone number, whatever the digits, spacing or country-code form."""
    left, right = _local_number(a), _local_number(b)
    return bool(left) and left == right


def _bare_url(value: str) -> str:
    url = _SCHEME.sub("", value.strip().lower())
    url = url.removeprefix("www.")
    return url.rstrip("/")


def same_url(a: str, b: str) -> bool:
    """The same address, ignoring case, the scheme, a leading `www.` and any trailing `/`."""
    return _bare_url(a) == _bare_url(b)


def _levenshtein(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def cer(reference: str, hypothesis: str) -> float:
    """Character error rate: edit distance over the reference length, after normalize, no spaces.

    An empty reference gives 0.0 for an empty hypothesis and 1.0 for any other.
    """
    ref = normalize(reference).replace(" ", "")
    hyp = normalize(hypothesis).replace(" ", "")
    if not ref:
        return 0.0 if not hyp else 1.0
    return _levenshtein(ref, hyp) / len(ref)


_QUESTION = re.compile(r"[^.!؟?\n]*[؟?]")
_PUNCTUATION = re.compile(r"[^\w\s]")
_SPACES = re.compile(r" +")


def asks(reply: str, name: str) -> bool:
    """Whether a question in the reply asks for the tier `name`, by `ASK_KEYWORDS`."""
    for question in _QUESTION.findall(reply):
        text = f" {_SPACES.sub(' ', _PUNCTUATION.sub(' ', normalize(question))).strip()} "
        if any(keyword in text for keyword in ASK_KEYWORDS[name]):
            return True
    return False


# --- matching a field against its expectation -----------------------------------------------------


def _is_empty(value: object) -> bool:
    return value is None or value == "" or value == []


def _exact_set(
    expected: Sequence[Any], got: Sequence[Any], same: Callable[[Any, Any], bool]
) -> bool:
    """Every expected item matched by its own got item, and no got item left over."""
    if len(expected) != len(got):
        return False

    def match(i: int, used: frozenset[int]) -> bool:
        if i == len(expected):
            return True
        return any(
            j not in used and same(expected[i], g) and match(i + 1, used | {j})
            for j, g in enumerate(got)
        )

    return match(0, frozenset())


def _one_of(value: str, alternatives: Sequence[str]) -> bool:
    return normalize(value) in {normalize(a) for a in alternatives}


def _same_skill(expected: SkillExpect, got: SkillItem) -> bool:
    return (
        _one_of(got.label, expected.label)
        and (expected.category == ANY or got.category in expected.category)
        and (expected.level == ANY or got.level == expected.level)
    )


def _same_contact(expected: ContactItem, got: ContactItem) -> bool:
    if expected.kind != got.kind:
        return False
    if expected.kind == ContactKind.email:
        return expected.value.strip().casefold() == got.value.strip().casefold()
    if expected.kind in (ContactKind.phone, ContactKind.whatsapp):
        return same_phone(expected.value, got.value)
    raise ValueError(f"no comparison rule for contact kind {expected.kind!r}")


def _unique(items: Sequence[Any], key: Callable[[Any], object] = lambda v: v) -> list[Any]:
    """The items without repeats (by `key`), first one kept."""
    seen: set[object] = set()
    out = []
    for item in items:
        k = key(item)
        if k not in seen:
            seen.add(k)
            out.append(item)
    return out


def _same_link(expected: SocialLinkItem, got: SocialLinkItem) -> bool:
    return expected.kind == got.kind and same_url(expected.url, got.url)


def _matches_values(name: str, values: tuple[Any, ...], value: object) -> bool:
    if name in TEXT_FIELDS:
        return _one_of(str(value), values)
    items = cast("list[Any]", value)
    if name == "skills":
        return _exact_set(values, items, _same_skill)
    if name == "industries":
        unique = _unique(items, normalize)
        return _exact_set(values, unique, lambda alternatives, got: _one_of(got, alternatives))
    if name == "contacts":
        return _exact_set(values, items, _same_contact)
    if name == "socialLinks":
        return _exact_set(values, items, _same_link)
    if name == "availableFor":
        return _exact_set(values, _unique(items), lambda a, b: a == b)
    return value in values  # strength, seniority: enums match exactly


def _correct(name: str, expect: Expect, value: object, reply: str) -> bool:
    if expect.kind == ANY:
        return True
    if expect.kind == EMPTY:
        return _is_empty(value)
    if expect.kind == "contains":
        text = normalize(str(value))
        return any(normalize(v) in text for v in expect.values)
    if _matches_values(name, expect.values, value):
        return True
    return expect.or_ask and _is_empty(value) and asks(reply, TIER_OF[name])


def _canonical(value: object) -> str:
    """A field's value for "did it change": lists compare as sets, in no particular order."""
    if isinstance(value, list):
        return json.dumps(sorted(json.dumps(v, sort_keys=True) for v in value))
    return json.dumps(value, sort_keys=True)


def _has_existing_skill(expected: SkillExpect, skills: Sequence[SkillItem]) -> bool:
    return any(_one_of(s.label, expected.label) for s in skills)


# --- grading a turn -------------------------------------------------------------------------------


def _quotes_its_guess(case: TurnCase, draft: Draft) -> bool:
    """The reply quotes the expected address, or the one the model wrote (a misspelling is graded
    on the contacts field, not again here)."""
    contacts = draft.changes.get("contacts")
    wrote = (
        [
            item["value"]
            for item in contacts
            if isinstance(item, dict)
            and item.get("kind") == "email"
            and isinstance(item.get("value"), str)
        ]
        if isinstance(contacts, list)
        else []
    )
    reply = draft.reply.casefold()
    return all(q.casefold() in reply for q in case.reply_quotes) or any(
        w.casefold() in reply for w in wrote
    )


def grade_turn(
    case: TurnCase,
    start: FormState,
    draft: Draft,
    vocabulary: Vocabulary,
    *,
    start_declined: Collection[str],
    quotes: bool = True,
) -> TurnGrade:
    """Grade `draft` (the model's parsed answer) for `case`, from the form `start`.

    `quotes` is false for a browser transcript: it may already carry the address in Latin letters,
    so the model had nothing to guess and the case's `reply_quotes` do not apply.

    `start_declined` (required, by name) is the declined set the turn started from
    (`start_state`'s second value); it decides whether `declined` is a graded item. When neither it
    nor the case declines anything, a draft that declines something gets `declined` in `invented`.
    """
    del vocabulary  # the draft's skills were resolved against it by parse_draft
    end = apply_changes(start, draft.changes)
    before, after = start.model_dump(mode="json"), end.model_dump(mode="json")

    wrong: list[str] = []
    invented: list[str] = []
    overwritten: list[str] = []
    total = 0
    for name in FIELDS:
        value = getattr(end, name)
        expect = case.expect.get(name)
        if expect is None:
            if not _is_empty(before[name]) and _canonical(before[name]) != _canonical(after[name]):
                overwritten.append(name)
        elif expect.kind == EMPTY:
            if not _is_empty(value):
                invented.append(name)
        elif expect.kind in POSITIVE:
            total += 1
            if not _correct(name, expect, value, draft.reply):
                wrong.append(name)

    if case.declined or start_declined:
        total += 1
        if set(draft.declined) != set(case.declined):
            wrong.append(DECLINED)
    elif draft.declined:
        # Nothing was or should be declined: a decline is invented (it would stop a later question
        # for that field), and like any field expected empty it stays out of positive accuracy.
        invented.append(DECLINED)

    required_total = required_correct = 0
    names = {n: case.expect[n] for n in NAME_FIELDS if n in case.expect}
    if any(e.kind in POSITIVE for e in names.values()):
        required_total += 1
        required_correct += all(
            _correct(n, e, getattr(end, n), draft.reply) for n, e in names.items()
        )
    strength = case.expect.get("strength")
    if strength is not None and strength.kind in POSITIVE:
        required_total += 1
        required_correct += "strength" not in wrong

    skills = case.expect.get("skills")
    missed_existing = (
        skills is not None
        and skills.kind == "values"
        and any(s.existing and not _has_existing_skill(s, end.skills) for s in skills.values)
    )

    not_asked = [n for n in case.reply_asks if not asks(draft.reply, n)]
    asked_wrongly = [n for n in case.reply_not_asks if asks(draft.reply, n)]
    not_quoted = quotes and bool(case.reply_quotes) and not _quotes_its_guess(case, draft)
    return TurnGrade(
        case_id=case.id,
        fields_total=total,
        fields_correct=total - len(wrong),
        required_total=required_total,
        required_correct=required_correct,
        invented=invented,
        overwritten=overwritten,
        new_skill_when_existing=list(draft.new_skills) if missed_existing else [],
        reply_ok=not (not_asked or asked_wrongly or not_quoted),
        dropped=list(draft.dropped),
        wrong=wrong,
        reply_not_asked=not_asked,
        reply_asked_wrongly=asked_wrongly,
        reply_not_quoted=not_quoted,
    )
