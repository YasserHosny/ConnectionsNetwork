"""Parsing and applying the model's voice-add output (spec 8.3)."""

from __future__ import annotations

from typing import Any

import pytest

from connections_api.modules.assistant.contract import Draft, apply_changes, parse_draft
from connections_api.modules.assistant.fields import FormState
from connections_api.modules.assistant.prompt import VocabSkill, Vocabulary
from connections_api.modules.people.schemas import SkillCategory

VOCAB = Vocabulary(
    skills=[
        VocabSkill(label="Backend", category=SkillCategory.technical, aliases=["باك إند"]),
        VocabSkill(label="Figma", category=SkillCategory.technical),
    ],
    industries=[],
)


def out(**changes: Any) -> dict[str, Any]:  # noqa: ANN401 - any JSON value
    return {"changes": changes, "reply": "تمام", "declined": []}


def test_unknown_field_bad_enum_and_overlong_text_are_dropped() -> None:  # Review Focus 3
    d = parse_draft(
        {
            "changes": {
                "nickname": "x",
                "strength": "best",
                "profession": "a" * 201,
                "city": "القاهرة",
            },
            "reply": "تمام",
            "declined": [],
        },
        VOCAB,
    )
    assert d.changes == {"city": "القاهرة"}
    assert set(d.dropped) == {"nickname", "strength", "profession"}


def test_dropped_lists_names_only_never_values() -> None:
    d = parse_draft(out(strength="secret-value"), VOCAB)
    assert d.dropped == ["strength"]
    assert "secret-value" not in repr(d.dropped)


def test_connected_to_admin_is_not_changeable_by_the_model() -> None:
    d = parse_draft(out(connectedToAdmin=False, city="x"), VOCAB)
    assert d.changes == {"city": "x"}
    assert d.dropped == ["connectedToAdmin"]


def test_skill_resolves_to_canonical_label_through_normalisation_and_alias() -> None:
    d = parse_draft(out(skills=[{"label": "backend", "category": "other", "level": None}]), VOCAB)
    assert d.changes["skills"] == [{"label": "Backend", "category": "technical", "level": None}]
    assert d.new_skills == []
    d = parse_draft(
        out(skills=[{"label": "باك  إند", "category": "other", "level": "good"}]), VOCAB
    )
    assert d.changes["skills"] == [{"label": "Backend", "category": "technical", "level": "good"}]


def test_new_skill_is_kept_as_said_and_listed() -> None:
    d = parse_draft(out(skills=[{"label": "كاراتيه", "category": "sports", "level": None}]), VOCAB)
    assert d.changes["skills"] == [{"label": "كاراتيه", "category": "sports", "level": None}]
    assert d.new_skills == ["كاراتيه"]


def test_duplicate_skills_collapse_to_the_first() -> None:
    skills = [
        {"label": "backend", "category": "other", "level": "basic"},
        {"label": "باك إند", "category": "other", "level": "expert"},
        {"label": "Backend", "category": "technical", "level": None},
    ]
    d = parse_draft(out(skills=skills), VOCAB)
    assert d.changes["skills"] == [{"label": "Backend", "category": "technical", "level": "basic"}]


def test_a_list_with_one_bad_item_is_dropped_whole() -> None:
    d = parse_draft(
        out(
            contacts=[{"kind": "phone", "value": "0100"}, {"kind": "carrier-pigeon", "value": "x"}],
            city="x",
        ),
        VOCAB,
    )
    assert "contacts" not in d.changes
    assert d.dropped == ["contacts"]
    assert d.changes == {"city": "x"}


def test_bare_linkedin_host_is_rewritten_to_https() -> None:
    d = parse_draft(
        out(socialLinks=[{"kind": "linkedin", "url": "linkedin.com/in/someone"}]), VOCAB
    )
    assert d.changes["socialLinks"] == [
        {"kind": "linkedin", "url": "https://linkedin.com/in/someone"}
    ]


@pytest.mark.parametrize("length", [492, 493, 500])
def test_a_bare_url_that_no_longer_fits_once_rewritten_is_dropped(length: int) -> None:
    # A bare host is stored with "https://" in front (8 more characters); the form's limit is 500.
    url = "linkedin.com/in/" + "x" * (length - len("linkedin.com/in/"))
    assert len(url) == length
    d = parse_draft(out(socialLinks=[{"kind": "linkedin", "url": url}], city="x"), VOCAB)
    if length + len("https://") <= 500:
        assert d.changes["socialLinks"] == [{"kind": "linkedin", "url": "https://" + url}]
        assert d.dropped == []
    else:
        assert "socialLinks" not in d.changes and d.dropped == ["socialLinks"]
    assert d.changes["city"] == "x"
    apply_changes(FormState(), d.changes)  # the kept end state always fits the form


def test_null_and_an_empty_list_leave_a_field_unchanged() -> None:
    # The schema makes every field required (an optional one per field is "too complex" for
    # structured outputs), so the model sends null or [] for each field it does not change.
    d = parse_draft(out(city=None, strength=None, skills=[], contacts=[], profession="x"), VOCAB)
    assert d.changes == {"profession": "x"}
    assert d.dropped == []


def test_cleared_fields_are_reset() -> None:
    d = parse_draft(
        {"changes": {}, "cleared": ["city", "strength", "skills"], "reply": "x", "declined": []},
        VOCAB,
    )
    assert d.changes == {"city": None, "strength": None, "skills": None}
    assert d.dropped == []


def test_a_value_wins_over_clearing_the_same_field() -> None:
    d = parse_draft(
        {"changes": {"city": "Giza"}, "cleared": ["city"], "reply": "x", "declined": []}, VOCAB
    )
    assert d.changes == {"city": "Giza"}


def test_a_rejected_value_never_turns_into_a_clear() -> None:
    # The form keeps its current city when the replacement is invalid, even if it is also cleared.
    d = parse_draft(
        {"changes": {"city": "x" * 1000}, "cleared": ["city"], "reply": "x", "declined": []}, VOCAB
    )
    assert d.changes == {}
    assert d.dropped == ["city"]


def test_cleared_unknown_and_unchangeable_names_are_dropped() -> None:
    d = parse_draft(
        {
            "changes": {},
            "cleared": ["nickname", "connectedToAdmin", "city", "city", 3, {"x": "secret"}],
            "reply": "x",
            "declined": [],
        },
        VOCAB,
    )
    assert d.changes == {"city": None}
    assert d.dropped == ["nickname", "connectedToAdmin", "cleared"]
    assert "secret" not in repr(d.dropped)


def test_cleared_not_a_list_is_dropped() -> None:
    d = parse_draft({"changes": {}, "cleared": "city", "reply": "x", "declined": []}, VOCAB)
    assert d.changes == {}
    assert d.dropped == ["cleared"]


def test_values_are_json_like_and_trimmed() -> None:
    d = parse_draft(out(strength="strong", city="  Cairo  ", availableFor=["freelance"]), VOCAB)
    assert d.changes == {"strength": "strong", "city": "Cairo", "availableFor": ["freelance"]}
    assert type(d.changes["strength"]) is str


def test_declined_is_filtered_to_declinable_and_deduplicated() -> None:
    d = parse_draft(
        {"changes": {}, "reply": "x", "declined": ["phone", "strength", "phone", 3, "skills"]},
        VOCAB,
    )
    assert d.declined == ["phone", "skills"]


def test_declined_not_a_list_is_empty_and_dropped() -> None:
    d = parse_draft({"changes": {}, "reply": "x", "declined": "phone"}, VOCAB)
    assert d.declined == []
    assert d.dropped == ["declined"]


def test_reply_is_trimmed_and_capped_at_500() -> None:
    d = parse_draft({"changes": {}, "reply": "  " + "ب" * 600 + "  ", "declined": []}, VOCAB)
    assert d.reply == "ب" * 500


@pytest.mark.parametrize("reply", [None, 5, ["x"]])
def test_missing_or_non_string_reply_is_empty_and_dropped(reply: object) -> None:
    d = parse_draft({"changes": {}, "reply": reply, "declined": []}, VOCAB)
    assert d.reply == ""
    assert d.dropped == ["reply"]


def test_non_dict_output_is_an_empty_draft() -> None:
    d = parse_draft("oops", VOCAB)
    assert d == Draft(changes={}, reply="", declined=[], new_skills=[], dropped=["<root>"])


@pytest.mark.parametrize("output", [None, 3, [], [{"changes": {}}], True, 1.5])
def test_parse_draft_never_raises_on_json_like_input(output: object) -> None:
    assert parse_draft(output, VOCAB).dropped == ["<root>"]


def test_changes_that_is_not_an_object_is_dropped() -> None:
    d = parse_draft({"changes": ["city"], "reply": "x", "declined": []}, VOCAB)
    assert d.changes == {}
    assert d.dropped == ["changes"]


def test_apply_changes_clears_with_none_and_replaces_lists() -> None:
    form = FormState.model_validate(
        {
            "nameAr": "أحمد",
            "city": "القاهرة",
            "strength": "strong",
            "skills": [{"label": "Backend", "category": "technical", "level": None}],
            "industries": ["Retail"],
            "connectedToAdmin": False,
        }
    )
    new = apply_changes(
        form,
        {
            "city": None,
            "strength": None,
            "skills": None,
            "industries": ["Banking", "Retail"],
            "profession": "مهندس",
        },
    )
    assert new.city == "" and new.strength is None and new.skills == []
    assert new.industries == ["Banking", "Retail"]
    assert new.profession == "مهندس"
    assert new.nameAr == "أحمد" and new.connectedToAdmin is False
    assert form.city == "القاهرة" and form.industries == ["Retail"]  # the input is not mutated


def test_apply_changes_never_touches_connected_to_admin() -> None:
    new = apply_changes(FormState(), {"connectedToAdmin": False})
    assert new.connectedToAdmin is True


def test_parse_then_apply_round_trip() -> None:
    d = parse_draft(
        out(
            nameAr="أحمد",
            skills=[{"label": "backend", "category": "other", "level": None}],
            contacts=[{"kind": "phone", "value": "01001234567"}],
        ),
        VOCAB,
    )
    form = apply_changes(FormState(), d.changes)
    assert form.nameAr == "أحمد"
    assert [s.label for s in form.skills] == ["Backend"]
    assert form.contacts[0].value == "01001234567"
