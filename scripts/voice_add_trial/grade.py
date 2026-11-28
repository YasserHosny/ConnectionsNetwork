"""Grading one model answer against a trial case (spec 9, step 4). No LLM judge.

The end state is `apply_changes(start, draft.changes)`. Every field whose `Expect` is not `any` is
one graded item, and `declined` is one more graded item in every turn (the exact set). How each
kind of expectation matches is described in `cases.py`; the list fields are exact sets: every
expected item matched by exactly one end-state item, and nothing left over.

Two counts matter most (spec 9.4):
- invented: a field the case expects empty that the end state fills;
- overwritten: a field that had a value at the start, has no expectation in this turn's case (the
  utterance did not touch it), and changed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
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
REQUIRED_TIERS = ("name", "strength")

# What a reply says when it asks for a tier name, in Egyptian Arabic and English. Matched as
# substrings of the normalised reply, padded with a space at each end, so a keyword with a leading
# space (" work") only matches at the start of a word ("network" does not ask for a job).
_RAW_ASK_KEYWORDS: dict[str, tuple[str, ...]] = {
    "name": ("اسم", "اسمه", "اسمها", "name"),
    "strength": (
        "علاقت",  # علاقتك / علاقتكم
        "علاقة",
        "قوية",
        "ضعيفة",
        "معرفة",
        "strength",
        "relationship",
        "how well",
        "how close",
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
    "phone": ("رقم", "تليفون", "موبايل", "واتساب", "phone", "number", "whatsapp"),
}
assert set(_RAW_ASK_KEYWORDS) == set(ASKABLE), "every askable tier name needs keywords"


def _keyword(word: str) -> str:
    """A keyword normalised like the reply, keeping a leading space (a start-of-word marker)."""
    return (" " if word.startswith(" ") else "") + normalize(word)


# Normalised once; the keyword lists above stay readable.
ASK_KEYWORDS: dict[str, tuple[str, ...]] = {
    name: tuple(dict.fromkeys(_keyword(w) for w in words))
    for name, words in _RAW_ASK_KEYWORDS.items()
}


@dataclass(frozen=True)
class TurnGrade:
    """The grade of one model answer for one case. `wrong` names the graded items that failed."""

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


def asks(reply: str, name: str) -> bool:
    """Whether the reply asks for the tier `name`, by `ASK_KEYWORDS`."""
    text = f" {normalize(reply)} "
    return any(keyword in text for keyword in ASK_KEYWORDS[name])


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
    return same_phone(expected.value, got.value)


def _same_link(expected: SocialLinkItem, got: SocialLinkItem) -> bool:
    return expected.kind == got.kind and same_url(expected.url, got.url)


def _matches_values(name: str, values: tuple[Any, ...], value: object) -> bool:
    if name in TEXT_FIELDS:
        return _one_of(str(value), values)
    items = cast("list[Any]", value)
    if name == "skills":
        return _exact_set(values, items, _same_skill)
    if name == "industries":
        return _exact_set(values, items, lambda alternatives, got: _one_of(got, alternatives))
    if name == "contacts":
        return _exact_set(values, items, _same_contact)
    if name == "socialLinks":
        return _exact_set(values, items, _same_link)
    if name == "availableFor":
        return _exact_set(values, items, lambda a, b: a == b)
    return value in values  # strength, seniority: enums match exactly


def _correct(name: str, expect: Expect, value: object, reply: str) -> bool:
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


def grade_turn(case: TurnCase, start: FormState, draft: Draft, vocabulary: Vocabulary) -> TurnGrade:
    """Grade `draft` (the model's parsed answer) for `case`, from the form `start`."""
    del vocabulary  # the draft's skills were resolved against it by parse_draft
    end = apply_changes(start, draft.changes)
    before, after = start.model_dump(mode="json"), end.model_dump(mode="json")

    wrong: list[str] = []
    invented: list[str] = []
    overwritten: list[str] = []
    total = required_total = required_correct = 0
    for name in FIELDS:
        value = getattr(end, name)
        expect = case.expect.get(name)
        if expect is None:
            if not _is_empty(before[name]) and _canonical(before[name]) != _canonical(after[name]):
                overwritten.append(name)
            continue
        if expect.kind == ANY:
            continue
        total += 1
        ok = _correct(name, expect, value, draft.reply)
        if not ok:
            wrong.append(name)
        if TIER_OF.get(name) in REQUIRED_TIERS:
            required_total += 1
            required_correct += ok
        if expect.kind == EMPTY and not _is_empty(value):
            invented.append(name)

    total += 1
    if set(draft.declined) != set(case.declined):
        wrong.append(DECLINED)

    skills = case.expect.get("skills")
    missed_existing = (
        skills is not None
        and skills.kind == "values"
        and any(s.existing and not _has_existing_skill(s, end.skills) for s in skills.values)
    )

    return TurnGrade(
        case_id=case.id,
        fields_total=total,
        fields_correct=total - len(wrong),
        required_total=required_total,
        required_correct=required_correct,
        invented=invented,
        overwritten=overwritten,
        new_skill_when_existing=list(draft.new_skills) if missed_existing else [],
        reply_ok=all(asks(draft.reply, n) for n in case.reply_asks)
        and not any(asks(draft.reply, n) for n in case.reply_not_asks),
        dropped=list(draft.dropped),
        wrong=wrong,
    )
