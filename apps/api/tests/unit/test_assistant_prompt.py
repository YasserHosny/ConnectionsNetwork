"""The voice-add prompt contract: system prompt, context, messages and output schema (spec 8.3)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from enum import StrEnum
from typing import Any

import pytest

from connections_api.modules.assistant.fields import (
    DECLINABLE,
    LIST_FIELDS,
    ContactItem,
    FormState,
    SkillItem,
)
from connections_api.modules.assistant.prompt import (
    OUTPUT_SCHEMA,
    SYSTEM_PROMPT,
    Turn,
    VocabSkill,
    Vocabulary,
    build_context,
    build_messages,
)
from connections_api.modules.people.schemas import (
    AvailableFor,
    ContactKind,
    Seniority,
    SkillCategory,
    SkillLevel,
    SocialLinkKind,
    Strength,
)

FORBIDDEN_KEYWORDS = {"minLength", "maxLength", "minimum", "maximum", "multipleOf", "pattern"}


def walk_objects(node: Any) -> Iterator[dict[str, Any]]:  # noqa: ANN401 - any JSON value
    """Every schema node of type object, at any depth (properties, items, anyOf branches)."""
    if isinstance(node, dict):
        if node.get("type") == "object":
            yield node
        for value in node.values():
            yield from walk_objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk_objects(value)


def find_keys(node: Any, keys: set[str]) -> set[str]:  # noqa: ANN401 - any JSON value
    found: set[str] = set()
    if isinstance(node, dict):
        found |= keys & node.keys()
        for value in node.values():
            found |= find_keys(value, keys)
    elif isinstance(node, list):
        for value in node:
            found |= find_keys(value, keys)
    return found


def node_at(schema: dict[str, Any], path: str) -> dict[str, Any]:
    """Follow a dotted path through `properties`; `[]` steps into array items."""
    node = schema
    for part in path.split("."):
        if part == "[]":
            node = node["items"]
        else:
            node = node["properties"][part]
    return node


def enum_values_at(schema: dict[str, Any], path: str) -> list[str]:
    """The enum of a field, looking through the `anyOf [enum, null]` of a nullable scalar."""
    node = node_at(schema, path)
    if node.get("type") == "array":
        node = node["items"]
    if "anyOf" in node:
        (node,) = [b for b in node["anyOf"] if b.get("type") != "null"]
    return node["enum"]


def values(enum: type[StrEnum]) -> set[str]:
    return {member.value for member in enum}


VOCAB = Vocabulary(
    skills=[
        VocabSkill(label="Gardening", category=SkillCategory.other, aliases=["زراعة"]),
        VocabSkill(label="Accounting", category=SkillCategory.business),
    ],
    industries=["Retail"],
)


# --- system prompt ---------------------------------------------------------------------------


def test_system_prompt_names_every_form_field_and_the_output_keys() -> None:
    for name in FormState.model_fields:
        assert name in SYSTEM_PROMPT, name
    for key in ("changes", "reply", "declined", "vocabulary", "form", "missing"):
        assert key in SYSTEM_PROMPT, key


def test_system_prompt_strength_rule_covers_just_met() -> None:
    rule = SYSTEM_PROMPT.split("4. Strength:")[1].split("5. Skills:")[0]
    assert "just_met" in rule
    assert "card" in rule  # only a card from the person: just_met
    assert "weak for a slight one" in rule  # a single meeting stays weak
    never_invent = SYSTEM_PROMPT.split("2. Never invent.")[1].split("3. Names:")[0]
    assert "just_met" not in never_invent


# Rule 2 as it stood when its wording was measured (2026-12-06). Any note added to it made the
# model drop stated values elsewhere, so it is pinned byte for byte.
RULE_2 = (
    " This rule comes before every other. Every value must come from what the admin said. Do not"
    " add a skill, an industry, a seniority, an availableFor value, a country, a contact or a note"
    " that was not stated. A choice or list value is set only by the statements that its"
    " definition above or the rules below name, never from what is typical for a job, a trade or"
    " a company. When you are not sure, leave the field alone. You may ask about a required or"
    " important field instead.\n"
)


def test_system_prompt_rule_2_is_unchanged() -> None:
    assert SYSTEM_PROMPT.split("2. Never invent.")[1].split("3. Names:")[0] == RULE_2


def test_system_prompt_just_met_is_a_card_only_or_a_meeting_unknown_and_secondhand_is_unset() -> (
    None
):
    rule = SYSTEM_PROMPT.split("4. Strength:")[1].split("5. Skills:")[0]
    # just_met, first branch: only the person's card, from the person, and nothing more.
    assert "they only got the person's card from them" in rule
    # just_met, second branch: they met, and the person may not know who the admin is.
    assert "they met the person and the person may not know who the admin is" in rule
    # A meeting the person would remember stays weak.
    assert "A single meeting where the person would know who the admin is stays weak." in rule
    assert "weak for a slight one" in rule
    # Details passed on by someone else, never met and no card: no strength from that alone.
    assert "someone else passed on" in rule
    assert "never met them or got a card from them, leave strength unset" in rule


def test_system_prompt_asks_strength_with_four_choices() -> None:
    assert "offer the four choices" in SYSTEM_PROMPT


def test_system_prompt_names_every_tier_name() -> None:
    for name in ("name", "strength", "profession", "skills", "phone", "whatsapp", "email"):
        assert name in SYSTEM_PROMPT, name


def test_system_prompt_is_the_same_whatever_the_form() -> None:
    # Nothing volatile reaches the cached prefix, and no trial answer leaks into it.
    assert "فودافون" not in SYSTEM_PROMPT and "Backend" not in SYSTEM_PROMPT
    assert "أحمد سمير" not in SYSTEM_PROMPT and "Figma" not in SYSTEM_PROMPT
    assert isinstance(SYSTEM_PROMPT, str) and SYSTEM_PROMPT == SYSTEM_PROMPT.strip()


def test_system_prompt_names_every_enum_value() -> None:
    for enum in (Strength, SkillLevel, SkillCategory, Seniority, AvailableFor):
        for value in values(enum):
            assert value in SYSTEM_PROMPT, value
    for enum in (SocialLinkKind, ContactKind):
        for value in values(enum):
            assert value in SYSTEM_PROMPT, value


# --- context ---------------------------------------------------------------------------------


def test_context_is_deterministic_and_carries_vocabulary_form_declined_missing() -> None:
    form = FormState()
    assert build_context(VOCAB, form, ["profession"]) == build_context(VOCAB, form, ["profession"])
    doc = json.loads(build_context(VOCAB, form, []))
    assert set(doc) == {"vocabulary", "form", "declined", "missing"}
    assert doc["missing"] == ["name", "strength", "profession", "skills", "phone"]
    assert doc["form"] == form.model_dump(mode="json")
    assert doc["vocabulary"] == {
        "skills": [
            {"label": "Gardening", "category": "other", "aliases": ["زراعة"]},
            {"label": "Accounting", "category": "business", "aliases": []},
        ],
        "industries": ["Retail"],
    }


def test_context_sorts_declined_and_drops_declined_from_missing() -> None:
    doc = json.loads(build_context(VOCAB, FormState(), {"phone", "profession"}))
    assert doc["declined"] == ["phone", "profession"]
    assert doc["missing"] == ["name", "strength", "skills"]


def test_context_keeps_only_declinable_names_in_declined() -> None:
    doc = json.loads(build_context(VOCAB, FormState(), ["city", "name", "skills", "skills"]))
    assert doc["declined"] == ["skills"]
    assert doc["missing"] == ["name", "strength", "profession", "phone"]


def test_context_is_sorted_key_json_with_arabic_unescaped() -> None:
    form = FormState(nameAr="منى", contacts=[ContactItem(kind=ContactKind.phone, value="0100")])
    text = build_context(VOCAB, form, [])
    assert "منى" in text and "\\u" not in text
    assert text == json.dumps(json.loads(text), sort_keys=True, ensure_ascii=False)


def test_context_never_contains_connect_to_person_ids() -> None:
    doc = json.loads(build_context(VOCAB, FormState(connectedToAdmin=False), []))
    assert doc["form"]["connectedToAdmin"] is False
    assert "connectTo" not in doc["form"]
    assert "strength" not in doc["missing"]


def test_context_carries_the_filled_form() -> None:
    form = FormState(
        nameLatin="Sam",
        strength=Strength.weak,
        skills=[SkillItem(label="Accounting", category=SkillCategory.business)],
    )
    doc = json.loads(build_context(VOCAB, form, []))
    assert doc["form"]["skills"] == [{"label": "Accounting", "category": "business", "level": None}]
    assert doc["missing"] == ["profession", "phone"]


# --- messages --------------------------------------------------------------------------------


def test_messages_with_no_history_are_the_utterance_alone() -> None:
    assert build_messages([], "hello") == [{"role": "user", "content": "hello"}]


def test_messages_alternate_and_keep_last_ten_turns() -> None:
    history = [Turn(utterance=f"u{i}", reply=f"r{i}") for i in range(12)]
    messages = build_messages(history, "now")
    assert len(messages) == 21
    assert [m["role"] for m in messages] == ["user", "assistant"] * 10 + ["user"]
    assert messages[0] == {"role": "user", "content": "u2"}
    assert messages[1] == {"role": "assistant", "content": "r2"}
    assert messages[-2] == {"role": "assistant", "content": "r11"}
    assert messages[-1] == {"role": "user", "content": "now"}


def test_a_blank_reply_is_left_out_so_no_empty_message_is_sent() -> None:
    # The gateway refuses empty content; two user messages in a row are allowed (they merge).
    history = [
        Turn(utterance="u0", reply=""),
        Turn(utterance="u1", reply="  \n"),
        Turn(utterance="u2", reply="r2"),
    ]

    messages = build_messages(history, "now")

    assert messages == [
        {"role": "user", "content": "u0"},
        {"role": "user", "content": "u1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "r2"},
        {"role": "user", "content": "now"},
    ]
    assert all(m["content"].strip() for m in messages)


# --- output schema ---------------------------------------------------------------------------


def test_output_schema_top_level_is_changes_cleared_reply_declined() -> None:
    assert OUTPUT_SCHEMA["type"] == "object"
    assert set(OUTPUT_SCHEMA["properties"]) == {"changes", "cleared", "reply", "declined"}
    assert sorted(OUTPUT_SCHEMA["required"]) == ["changes", "cleared", "declined", "reply"]
    cleared = OUTPUT_SCHEMA["properties"]["cleared"]
    changeable = set(FormState.model_fields) - {"connectedToAdmin"}
    assert cleared["type"] == "array" and set(cleared["items"]["enum"]) == changeable
    assert OUTPUT_SCHEMA["properties"]["reply"]["type"] == "string"
    declined = OUTPUT_SCHEMA["properties"]["declined"]
    assert declined["type"] == "array" and declined["items"]["enum"] == list(DECLINABLE)


def test_output_schema_is_structured_output_safe() -> None:
    objects = list(walk_objects(OUTPUT_SCHEMA))
    assert len(objects) >= 5  # top, changes, skill, social link, contact
    for obj in objects:
        assert obj.get("additionalProperties") is False, obj
    assert not find_keys(OUTPUT_SCHEMA, FORBIDDEN_KEYWORDS)
    assert "$ref" not in json.dumps(OUTPUT_SCHEMA)  # no recursion


def test_output_schema_changes_are_the_form_fields_all_required() -> None:
    changes = OUTPUT_SCHEMA["properties"]["changes"]
    assert set(changes["properties"]) == set(FormState.model_fields) - {"connectedToAdmin"}
    assert "connectedToAdmin" not in changes["properties"]
    assert "connectTo" not in changes["properties"]
    assert sorted(changes["required"]) == sorted(changes["properties"])


def count_unions(node: Any) -> int:  # noqa: ANN401 - any JSON value
    if isinstance(node, dict):
        own = int("anyOf" in node or isinstance(node.get("type"), list))
        return own + sum(count_unions(value) for value in node.values())
    if isinstance(node, list):
        return sum(count_unions(value) for value in node)
    return 0


def test_output_schema_stays_within_structured_output_complexity_limits() -> None:
    # Anthropic refused the earlier schema, whose 16 change fields were all optional, with "Schema
    # is too complex" (after ~100 s of compiling); it allows at most 16 union-typed parameters.
    for obj in walk_objects(OUTPUT_SCHEMA):
        assert sorted(obj.get("required", [])) == sorted(obj["properties"]), obj
    assert count_unions(OUTPUT_SCHEMA) <= 16


def test_output_schema_scalars_are_nullable_and_lists_are_not() -> None:
    changes = OUTPUT_SCHEMA["properties"]["changes"]["properties"]
    for name, node in changes.items():
        if name in LIST_FIELDS:
            assert node["type"] == "array", name
            assert "anyOf" not in node, name
        else:
            assert {"type": "null"} in node["anyOf"], name
            assert len(node["anyOf"]) == 2, name


@pytest.mark.parametrize(
    ("path", "enum"),
    [
        ("changes.strength", Strength),
        ("changes.seniority", Seniority),
        ("changes.availableFor", AvailableFor),
        ("changes.skills.[].category", SkillCategory),
        ("changes.skills.[].level", SkillLevel),
        ("changes.socialLinks.[].kind", SocialLinkKind),
        ("changes.contacts.[].kind", ContactKind),
    ],
)
def test_output_schema_enums_come_from_people_schemas(path: str, enum: type[StrEnum]) -> None:
    # null is a separate anyOf branch, never a member of the enum
    assert set(enum_values_at(OUTPUT_SCHEMA, path)) == values(enum)


def test_output_schema_list_items_require_every_key() -> None:
    changes = OUTPUT_SCHEMA["properties"]["changes"]["properties"]
    assert sorted(changes["skills"]["items"]["required"]) == ["category", "label", "level"]
    assert sorted(changes["socialLinks"]["items"]["required"]) == ["kind", "url"]
    assert sorted(changes["contacts"]["items"]["required"]) == ["kind", "value"]
    assert changes["industries"]["items"] == {"type": "string"}


def test_system_prompt_owner_words_name_the_business_and_exclude_friend_and_decider() -> None:
    # Bare "صاحب" collides with "صاحبي" (my friend) and "صاحب القرار" (the decision maker).
    assert "owner, صاحب)" not in SYSTEM_PROMPT
    for owner in ("صاحب شركة", "صاحب محل", "صاحب مصنع"):
        assert owner in SYSTEM_PROMPT, owner
    assert "صاحبي" in SYSTEM_PROMPT and "my friend" in SYSTEM_PROMPT
    assert "صاحب القرار" in SYSTEM_PROMPT


def test_system_prompt_skill_from_a_trade_is_a_manual_trade_or_craft_only() -> None:
    assert "practises a manual trade or craft" in SYSTEM_PROMPT
    assert "is not a skill by itself" in SYSTEM_PROMPT


def test_system_prompt_egyptian_honorifics_are_titles_not_names() -> None:
    names_rule = SYSTEM_PROMPT.split("3. Names:")[1].split("4. Strength:")[0]
    for title in ("عم", "حاج", "أستاذ", "باشمهندس", "دكتور"):
        assert title in names_rule, title
    assert "not part of the name" in names_rule
    assert "دكتورة" in names_rule and "only when it is the person's job" in names_rule


def test_system_prompt_turns_spoken_emails_into_an_address_and_quotes_a_guess() -> None:
    # Browser speech (ar-EG) heard "noha dot ali at gmail dot com" as "نهى دوت علي الجيميل.com".
    contacts_rule = SYSTEM_PROMPT.split("7. Contacts:")[1].split("8. Social links:")[0]
    for spoken in ("دوت", "آت", "اندرسكور", "الجيميل", "هوتميل", "ياهو"):
        assert spoken in contacts_rule, spoken
    assert "سارة دوت محمود الهوتميل.com" in contacts_rule
    assert "sara.mahmoud@hotmail.com" in contacts_rule
    # The trial's own sentence (case 18) stays out of the prompt, so the trial measures the rule.
    assert "نهى" not in SYSTEM_PROMPT and "noha" not in SYSTEM_PROMPT
    assert "most common spelling" in contacts_rule
    assert "exception to rules 2 and 3" in contacts_rule
    # Not repeated in rule 2: any exception named there made the model drop stated values too
    # (case 15's industry: 2 of 5 calls with a note in rule 2, 5 of 5 without, 2026-12-06).
    never_invent = SYSTEM_PROMPT.split("2. Never invent.")[1].split("3. Names:")[0]
    assert "email" not in never_invent
    reply_rules = SYSTEM_PROMPT.split("# The reply")[1].split("# Output")[0]
    assert "quote the address" in reply_rules
