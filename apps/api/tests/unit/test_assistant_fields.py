"""The assistant's form model and the field tiers of spec 8.4."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from connections_api.modules.assistant.fields import (
    DECLINABLE,
    IMPORTANT,
    LIST_FIELDS,
    OPTIONAL,
    REQUIRED,
    ContactItem,
    FormState,
    SkillItem,
    drop_invalid_items,
    missing,
)
from connections_api.modules.people.schemas import ContactKind, SkillCategory, Strength


def test_tiers_are_the_spec_tiers() -> None:
    assert REQUIRED == ("name", "strength")
    assert IMPORTANT == ("profession", "skills", "phone")
    assert DECLINABLE == IMPORTANT
    assert set(OPTIONAL) == {
        "headline",
        "organization",
        "seniority",
        "availableFor",
        "city",
        "country",
        "industries",
        "socialLinks",
        "email",
        "connectionNote",
        "adminNotes",
    }
    assert LIST_FIELDS == ("skills", "industries", "contacts", "socialLinks", "availableFor")


def test_defaults_are_an_empty_form_connected_to_the_admin() -> None:
    form = FormState()
    assert form.nameAr == "" and form.nameLatin == "" and form.profession == ""
    assert form.strength is None and form.seniority is None
    assert form.skills == [] and form.contacts == [] and form.availableFor == []
    assert form.connectedToAdmin is True


def test_missing_lists_required_then_important() -> None:
    assert missing(FormState(), []) == ["name", "strength", "profession", "skills", "phone"]


def test_either_name_satisfies_name() -> None:
    assert "name" not in missing(FormState(nameAr="أحمد"), [])
    assert "name" not in missing(FormState(nameLatin="Ahmed"), [])


def test_blank_name_does_not_count() -> None:
    assert missing(FormState(nameLatin="   "), [])[0] == "name"


def test_phone_or_whatsapp_satisfies_phone_but_email_does_not() -> None:
    email = FormState(contacts=[ContactItem(kind=ContactKind.email, value="a@b.co")])
    assert "phone" in missing(email, [])
    for kind in (ContactKind.phone, ContactKind.whatsapp):
        form = FormState(contacts=[ContactItem(kind=kind, value="01000000000")])
        assert "phone" not in missing(form, [])


def test_filled_fields_are_not_missing() -> None:
    form = FormState(
        nameAr="أحمد",
        strength=Strength.strong,
        profession="Engineer",
        skills=[SkillItem(label="Backend", category=SkillCategory.technical, level=None)],
        contacts=[ContactItem(kind=ContactKind.phone, value="01000000000")],
    )
    assert missing(form, []) == []


def test_missing_skips_declined_important_fields() -> None:
    assert missing(FormState(), ["profession", "phone"]) == ["name", "strength", "skills"]


def test_declining_a_required_field_does_not_hide_it() -> None:
    assert missing(FormState(), ["name", "strength"])[:2] == ["name", "strength"]


def test_strength_is_never_asked_when_not_connected_to_admin() -> None:
    assert missing(FormState(connectedToAdmin=False), []) == [
        "name",
        "profession",
        "skills",
        "phone",
    ]


def test_missing_ignores_unknown_declined_names() -> None:
    assert missing(FormState(), ["city", "bogus"]) == [
        "name",
        "strength",
        "profession",
        "skills",
        "phone",
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"strength": "best"},
        {"seniority": "boss"},
        {"availableFor": ["vacation"]},
        {"skills": [{"label": "X", "category": "magic", "level": None}]},
        {"skills": [{"label": "X", "category": "other", "level": "god"}]},
        {"skills": [{"label": "", "category": "other", "level": None}]},
        {"socialLinks": [{"kind": "myspace", "url": "https://x.com/a"}]},
        {"contacts": [{"kind": "fax", "value": "1"}]},
        {"nameAr": "ا" * 201},
        {"headline": "x" * 201},
        {"adminNotes": "x" * 4001},
        {"connectionNote": "x" * 4001},
        {"industries": ["x" * 101]},
        {"unknownField": "x"},
    ],
)
def test_form_rejects_bad_values(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        FormState(**bad)


def test_form_accepts_limits() -> None:
    form = FormState(adminNotes="x" * 4000, connectionNote="y" * 4000, headline="h" * 200)
    assert len(form.adminNotes) == 4000


def test_form_round_trips_the_camel_case_json_the_model_sees() -> None:
    form = FormState(nameAr="أحمد", strength=Strength.weak, connectedToAdmin=False)
    dumped = form.model_dump(mode="json")
    assert dumped["nameAr"] == "أحمد" and dumped["strength"] == "weak"
    assert dumped["connectedToAdmin"] is False
    assert FormState.model_validate(dumped) == form


def test_drop_invalid_items_keeps_valid_rows_and_leaves_the_rest_to_form_state() -> None:
    raw = {
        "organization": "x" * 300,
        "contacts": [{"kind": "phone", "value": "0100"}, {"kind": "phone", "value": " "}, "junk"],
        "socialLinks": "not a list",
    }

    cleaned = drop_invalid_items(raw)

    assert cleaned == {
        "organization": "x" * 300,
        "contacts": [{"kind": "phone", "value": "0100"}],
        "socialLinks": "not a list",
    }
    assert raw["contacts"] != cleaned["contacts"]  # type: ignore[index]  # the input is not changed
    assert drop_invalid_items("not a form") == "not a form"


def test_drop_invalid_items_covers_every_list_field() -> None:
    assert drop_invalid_items({name: [None] for name in LIST_FIELDS}) == {
        name: [] for name in LIST_FIELDS
    }
