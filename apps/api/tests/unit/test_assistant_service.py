"""draft_person: the shared prompt goes out, the checked draft comes back (spec 8.2, 8.3)."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import uuid4

import pytest

from connections_api.modules.assistant.card_prompt import (
    CARD_SYSTEM_PROMPT,
    CardImage,
    build_card_message,
)
from connections_api.modules.assistant.fields import FormState
from connections_api.modules.assistant.gateway import AssistantError
from connections_api.modules.assistant.prompt import (
    OUTPUT_SCHEMA,
    SYSTEM_PROMPT,
    Turn,
    VocabSkill,
    Vocabulary,
    build_context,
    build_messages,
)
from connections_api.modules.assistant.schemas import (
    Budget,
    CardDraftRequest,
    CardDraftResponse,
    GatewayResult,
    PersonDraftRequest,
    PersonDraftResponse,
)
from connections_api.modules.assistant.service import INPUT_CHAR_BUDGET, draft_card, draft_person
from connections_api.modules.people.schemas import SkillCategory

BUDGET = Budget(used_usd=1.0, cap_usd=10.0, warning=False)
VOCAB = Vocabulary(
    skills=[VocabSkill(label="Backend", category=SkillCategory.technical, aliases=["back-end"])],
    industries=["Fintech"],
)


class FakeLlm:
    def __init__(self, output: object) -> None:
        self.output = output
        self.last: dict[str, object] = {}

    def complete(self, **kwargs: object) -> GatewayResult:
        self.last = kwargs
        return GatewayResult(output=self.output, budget=BUDGET)


def req(**overrides: object) -> PersonDraftRequest:
    data: dict[str, Any] = {"utterance": "ahmed is a friend", "form": FormState()}
    return PersonDraftRequest.model_validate({**data, **overrides})


def run(output: object, **overrides: object) -> tuple[PersonDraftResponse, FakeLlm]:
    llm = FakeLlm(output)
    admin = uuid4()
    r = draft_person(
        gateway=llm,  # type: ignore[arg-type]
        vocabulary=VOCAB,
        admin_person_id=admin,
        req=req(**overrides),
    )
    assert llm.last["end_user_id"] == str(admin)
    return r, llm


def test_draft_sends_shared_contract_and_returns_parsed_changes() -> None:
    r, llm = run({"changes": {"nameAr": "أحمد"}, "reply": "علاقتك بيه إيه؟", "declined": []})

    assert llm.last["system"] == SYSTEM_PROMPT
    assert llm.last["output_schema"] == OUTPUT_SCHEMA
    assert r.changes == {"nameAr": "أحمد"}
    assert r.reply.startswith("علاقتك")
    assert r.declined == [] and r.new_skills == []
    assert r.budget == BUDGET


def test_context_and_messages_are_the_shared_builders() -> None:
    form = FormState(nameLatin="Ahmed")
    history = [Turn(utterance="hi", reply="who?")]

    _, llm = run(
        {"changes": {}, "reply": "", "declined": []},
        form=form,
        history=[{"utterance": "hi", "reply": "who?"}],
        declined=["phone"],
    )

    assert llm.last["context"] == build_context(VOCAB, form, ["phone"])
    assert llm.last["messages"] == build_messages(history, "ahmed is a friend")


def test_strength_dropped_when_not_connected_to_admin() -> None:  # Review Focus 4
    out = {"changes": {"strength": "strong", "nameAr": "أحمد"}, "reply": "ok", "declined": []}

    r, _ = run(out, form=FormState(connectedToAdmin=False))

    assert r.changes == {"nameAr": "أحمد"}


def test_strength_kept_when_connected_to_admin() -> None:
    out = {"changes": {"strength": "strong"}, "reply": "ok", "declined": []}

    r, _ = run(out, form=FormState(connectedToAdmin=True))

    assert r.changes == {"strength": "strong"}


def test_connected_to_admin_is_never_a_change() -> None:
    out = {"changes": {"connectedToAdmin": False, "nameAr": "x"}, "reply": "", "declined": []}

    r, _ = run(out)

    assert r.changes == {"nameAr": "x"}
    assert r.dropped_count == 1


def test_new_skills_marked() -> None:
    out = {
        "changes": {
            "skills": [
                {"label": "back-end", "category": "technical"},
                {"label": "Welding", "category": "technical"},
            ]
        },
        "reply": "",
        "declined": [],
    }

    r, _ = run(out)

    assert r.new_skills == ["Welding"]
    skills = r.changes["skills"]
    assert isinstance(skills, list)
    assert [s["label"] for s in skills] == ["Backend", "Welding"]


def test_declined_and_dropped_count_come_from_the_draft() -> None:
    out = {"changes": {"bogus": 1, "city": "x" * 500}, "reply": "r", "declined": ["phone", "nope"]}

    r, _ = run(out)

    assert r.declined == ["phone"]
    assert r.changes == {}
    assert r.dropped_count == 2


def test_unusable_output_is_an_empty_draft_not_an_error() -> None:
    r, _ = run("not an object")

    assert r.changes == {} and r.reply == "" and r.declined == [] and r.new_skills == []


# --- fitting the gateway's input limit ----------------------------------------------------------


def _sent_chars(call: dict[str, object]) -> int:
    """What the gateway counts against max_input_chars: system, context and every message."""
    messages = call["messages"]
    assert isinstance(messages, list)
    context = call["context"]
    assert isinstance(context, str)
    return len(str(call["system"])) + len(context) + sum(len(m["content"]) for m in messages)


def _big_vocabulary(skills: int) -> Vocabulary:
    return Vocabulary(
        skills=[
            VocabSkill(
                label=f"Skill number {i:03d}",
                category=SkillCategory.technical,
                aliases=[f"alias-{i:03d}"],
            )
            for i in range(skills)
        ],
        industries=[f"Industry {i:02d}" for i in range(40)],
    )


def _long_turns(count: int) -> list[dict[str, str]]:
    return [
        {"utterance": f"turn {i} " + "u" * 1990, "reply": f"r{i} " + "r" * 490}
        for i in range(count)
    ]


def test_a_large_vocabulary_and_long_history_are_trimmed_oldest_first_under_budget() -> None:
    vocabulary = _big_vocabulary(400)
    llm = FakeLlm({"changes": {}, "reply": "ok", "declined": []})
    history = _long_turns(10)
    full = (
        len(SYSTEM_PROMPT)
        + len(build_context(vocabulary, FormState(), []))
        + sum(len(t["utterance"]) + len(t["reply"]) for t in history)
        + len("ahmed is a friend")
    )
    assert full > INPUT_CHAR_BUDGET  # the case this test is about

    draft_person(
        gateway=llm,  # type: ignore[arg-type]
        vocabulary=vocabulary,
        admin_person_id=uuid4(),
        req=req(history=history),
    )

    assert _sent_chars(llm.last) <= INPUT_CHAR_BUDGET
    messages = llm.last["messages"]
    assert isinstance(messages, list)
    # The newest turns are kept, the oldest go, and the conversation still starts with the admin.
    assert messages[0]["role"] == "user"
    assert messages[-1] == {"role": "user", "content": "ahmed is a friend"}
    assert messages[-3]["content"].startswith("turn 9 ")
    assert not any(m["content"].startswith("turn 0 ") for m in messages)
    assert 1 < len(messages) < 21


def test_a_turn_that_fits_is_sent_with_all_its_history() -> None:
    _, llm = run({"changes": {}, "reply": "", "declined": []}, history=_long_turns(10))

    messages = llm.last["messages"]
    assert isinstance(messages, list)
    assert len(messages) == 21
    assert _sent_chars(llm.last) <= INPUT_CHAR_BUDGET


def test_a_turn_too_large_even_without_history_is_413_and_never_sent() -> None:
    llm = FakeLlm({"changes": {}, "reply": "", "declined": []})

    with pytest.raises(AssistantError) as excinfo:
        draft_person(
            gateway=llm,  # type: ignore[arg-type]
            vocabulary=_big_vocabulary(1500),
            admin_person_id=uuid4(),
            req=req(history=_long_turns(2)),
        )

    assert excinfo.value.status_code == 413
    assert excinfo.value.code == "assistant_input_too_large"
    assert llm.last == {}


# --- draft_card: a scanned card through person_scan (card-scan plan, Task 6) -------------------

TODAY = date(2026, 12, 7)
FRONT = CardImage(media_type="image/jpeg", data=b"\xff\xd8\xff front")
BACK = CardImage(media_type="image/jpeg", data=b"\xff\xd8\xff back")
UPLOAD_ID = uuid4()


def card_req(**overrides: object) -> CardDraftRequest:
    data: dict[str, Any] = {"form": {}, "mode": "add"}
    return CardDraftRequest.model_validate({**data, **overrides})


def run_card(
    output: object, images: list[CardImage] | None = None, **overrides: object
) -> tuple[CardDraftResponse, FakeLlm]:
    llm = FakeLlm(output)
    r = draft_card(
        gateway=llm,  # type: ignore[arg-type]
        vocabulary=VOCAB,
        admin_person_id=uuid4(),
        req=card_req(**overrides),
        images=images if images is not None else [FRONT, BACK],
        today=TODAY,
        upload_id=UPLOAD_ID,
    )
    return r, llm


def changes_of(**changes: object) -> dict[str, object]:
    return {"changes": changes, "reply": "", "declined": []}


def test_card_goes_to_person_scan_with_the_card_prompt_and_the_image_message() -> None:
    form = FormState(nameLatin="Sara")
    r, llm = run_card(
        changes_of(profession="Engineer"),
        form=form.model_dump(),
        declined=["phone"],
    )

    assert llm.last["use_case"] == "person_scan"
    assert llm.last["system"] == CARD_SYSTEM_PROMPT
    assert llm.last["output_schema"] == OUTPUT_SCHEMA
    assert llm.last["context"] == build_context(VOCAB, form, ["phone"])
    assert llm.last["messages"] == [build_card_message([FRONT, BACK], "add", TODAY)]
    assert r.card_upload_id == UPLOAD_ID
    assert r.changes["profession"] == "Engineer"


def test_history_turns_come_before_the_card_and_no_utterance_is_added() -> None:
    history = [{"utterance": "hi", "reply": "who?"}, {"utterance": "a friend", "reply": ""}]

    _, llm = run_card(changes_of(), images=[FRONT], history=history)

    assert llm.last["messages"] == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "who?"},
        {"role": "user", "content": "a friend"},
        build_card_message([FRONT], "add", TODAY),
    ]


def test_card_history_is_trimmed_oldest_first_under_the_budget() -> None:
    vocabulary = _big_vocabulary(400)
    llm = FakeLlm(changes_of())

    draft_card(
        gateway=llm,  # type: ignore[arg-type]
        vocabulary=vocabulary,
        admin_person_id=uuid4(),
        req=card_req(history=_long_turns(10)),
        images=[FRONT],
        today=TODAY,
        upload_id=UPLOAD_ID,
    )

    messages = llm.last["messages"]
    assert isinstance(messages, list)
    texts = [m["content"] for m in messages[:-1]] + [messages[-1]["content"][-1]["text"]]
    sent = len(CARD_SYSTEM_PROMPT) + len(str(llm.last["context"])) + sum(len(t) for t in texts)
    assert sent <= INPUT_CHAR_BUDGET
    assert messages[0]["role"] == "user"
    assert not any(
        isinstance(m["content"], str) and m["content"].startswith("turn 0 ") for m in messages
    )
    assert messages[-1] == build_card_message([FRONT], "add", TODAY)


def test_a_card_turn_too_large_even_without_history_is_413_and_never_sent() -> None:
    llm = FakeLlm(changes_of())

    with pytest.raises(AssistantError) as excinfo:
        draft_card(
            gateway=llm,  # type: ignore[arg-type]
            vocabulary=_big_vocabulary(1500),
            admin_person_id=uuid4(),
            req=card_req(),
            images=[FRONT],
            today=TODAY,
            upload_id=UPLOAD_ID,
        )

    assert excinfo.value.code == "assistant_input_too_large"
    assert llm.last == {}


# Strength.


def test_add_mode_sets_just_met_when_the_draft_sets_no_strength() -> None:
    r, _ = run_card(changes_of(nameLatin="Sara"))

    assert r.changes == {"nameLatin": "Sara", "strength": "just_met"}


def test_add_mode_keeps_a_strength_the_draft_sets() -> None:
    r, _ = run_card(changes_of(strength="weak"))

    assert r.changes == {"strength": "weak"}


def test_add_mode_never_overrides_a_strength_the_form_already_has() -> None:
    r, _ = run_card(changes_of(nameLatin="Sara"), form={"strength": "strong"})

    assert r.changes == {"nameLatin": "Sara"}


def test_add_mode_never_clears_strength() -> None:
    r, _ = run_card(
        {"changes": {}, "cleared": ["strength"], "reply": "", "declined": []},
        form={"strength": "strong"},
    )

    assert "strength" not in r.changes


def test_add_mode_keeps_a_strength_the_admin_already_chose_over_the_drafts() -> None:
    r, _ = run_card(changes_of(strength="weak", city="Cairo"), form={"strength": "strong"})

    assert r.changes == {"city": "Cairo"}


def test_add_mode_sets_no_strength_when_connected_to_someone_else() -> None:
    r, _ = run_card(changes_of(strength="strong", city="Cairo"), form={"connectedToAdmin": False})

    assert r.changes == {"city": "Cairo"}


@pytest.mark.parametrize("strength", ["strong", "just_met"])
def test_update_mode_drops_any_strength_change(strength: str) -> None:
    r, _ = run_card(changes_of(strength=strength, city="Cairo"), mode="update")

    assert r.changes == {"city": "Cairo"}


def test_update_mode_never_clears_strength() -> None:
    r, _ = run_card(
        {"changes": {}, "cleared": ["strength"], "reply": "", "declined": []},
        form={"strength": "weak"},
        mode="update",
    )

    assert r.changes == {}


def test_update_mode_never_clears_a_saved_field() -> None:
    r, _ = run_card(
        {
            "changes": {"profession": "Engineer"},
            "cleared": ["city", "headline", "seniority", "availableFor", "contacts", "adminNotes"],
            "reply": "",
            "declined": [],
        },
        form={
            "city": "Cairo",
            "headline": "Lead",
            "seniority": "manager",
            "availableFor": ["freelance"],
        },
        mode="update",
    )

    assert r.changes == {"profession": "Engineer"}


def test_update_mode_never_blanks_a_saved_text_field() -> None:
    r, _ = run_card(
        changes_of(organization="   ", headline="", city="Giza"),
        form={"organization": "Acme", "headline": "Lead", "city": "Cairo"},
        mode="update",
    )

    assert r.changes == {"city": "Giza"}


def test_add_mode_takes_blank_text_as_returned() -> None:
    r, _ = run_card(changes_of(organization="  ", nameLatin="Sara"))

    assert r.changes["organization"] == ""


def test_update_mode_drops_a_connection_note() -> None:
    r, _ = run_card(changes_of(connectionNote="Met at a fair", city="Cairo"), mode="update")

    assert r.changes == {"city": "Cairo"}


# The merge guard: a scan never loses the admin's notes or (in update mode) list items.

OLD_NOTES = "Met at the Cairo fair.\nLikes tea."
BLOCK = "From the card (2026-12-07):\nNational ID: 123"


@pytest.mark.parametrize("mode", ["add", "update"])
def test_notes_that_keep_the_old_text_verbatim_pass_unchanged(mode: str) -> None:
    value = f"{OLD_NOTES}\n\n{BLOCK}"

    r, _ = run_card(changes_of(adminNotes=value), form={"adminNotes": OLD_NOTES}, mode=mode)

    assert r.changes["adminNotes"] == value


@pytest.mark.parametrize("mode", ["add", "update"])
def test_a_returned_block_alone_is_appended_to_the_old_notes(mode: str) -> None:
    r, _ = run_card(changes_of(adminNotes=BLOCK), form={"adminNotes": OLD_NOTES}, mode=mode)

    assert r.changes["adminNotes"] == f"{OLD_NOTES}\n\n{BLOCK}"


def test_altered_old_text_is_cut_at_a_line_and_the_rest_appended() -> None:
    # The model dropped the old notes' last full stop: the matching first line is cut off, the
    # rest (the altered line and the block) is appended, so nothing of the old notes is lost.
    returned = f"Met at the Cairo fair.\nLikes tea\n\n{BLOCK}"

    r, _ = run_card(changes_of(adminNotes=returned), form={"adminNotes": OLD_NOTES})

    assert r.changes["adminNotes"] == f"{OLD_NOTES}\n\nLikes tea\n\n{BLOCK}"


def test_notes_are_never_cleared_by_a_scan() -> None:
    r, _ = run_card(
        {"changes": {}, "cleared": ["adminNotes"], "reply": "", "declined": []},
        form={"adminNotes": OLD_NOTES},
        mode="update",
    )

    assert "adminNotes" not in r.changes


def test_notes_over_the_limit_once_merged_are_dropped_not_cut() -> None:
    old = "o" * 3000

    r, _ = run_card(changes_of(adminNotes="n" * 1500), form={"adminNotes": old})

    assert "adminNotes" not in r.changes
    assert r.dropped_count == 1


def test_notes_on_an_empty_form_are_taken_as_returned() -> None:
    r, _ = run_card(changes_of(adminNotes=BLOCK))

    assert r.changes["adminNotes"] == BLOCK


EXISTING = {
    "contacts": [
        {"kind": "phone", "value": "+201000000001"},
        {"kind": "email", "value": "old@example.com"},
    ],
    "socialLinks": [{"kind": "website", "url": "https://old.example.com"}],
    "skills": [{"label": "Backend", "category": "technical", "level": None}],
    "industries": ["Fintech"],
}


def test_update_mode_re_adds_every_existing_list_item_the_draft_dropped() -> None:
    r, _ = run_card(
        changes_of(
            contacts=[
                {"kind": "email", "value": "old@example.com"},
                {"kind": "phone", "value": "+201000000002"},
            ],
            socialLinks=[{"kind": "linkedin", "url": "https://linkedin.com/in/sara"}],
            skills=[{"label": "Welding", "category": "technical"}],
            industries=["Banking"],
        ),
        form=EXISTING,
        mode="update",
    )

    # The admin's items first, in their order; the card's new ones after.
    assert r.changes["contacts"] == [
        {"kind": "phone", "value": "+201000000001"},
        {"kind": "email", "value": "old@example.com"},
        {"kind": "phone", "value": "+201000000002"},
    ]
    assert r.changes["socialLinks"] == [
        {"kind": "website", "url": "https://old.example.com"},
        {"kind": "linkedin", "url": "https://linkedin.com/in/sara"},
    ]
    assert r.changes["skills"] == [
        {"label": "Backend", "category": "technical", "level": None},
        {"label": "Welding", "category": "technical", "level": None},
    ]
    assert r.changes["industries"] == ["Fintech", "Banking"]
    assert r.new_skills == ["Welding"]


def test_update_mode_keeps_the_drafts_version_of_an_existing_item() -> None:
    r, _ = run_card(
        changes_of(skills=[{"label": "back-end", "category": "technical", "level": "expert"}]),
        form=EXISTING,
        mode="update",
    )

    assert r.changes["skills"] == [{"label": "Backend", "category": "technical", "level": "expert"}]


def test_update_mode_drops_a_list_change_that_only_removes_items() -> None:
    r, _ = run_card(
        {
            "changes": {"contacts": [{"kind": "phone", "value": "+201000000001"}]},
            "cleared": ["industries"],
            "reply": "",
            "declined": [],
        },
        form=EXISTING,
        mode="update",
    )

    assert "contacts" not in r.changes
    assert "industries" not in r.changes


def test_add_mode_lists_are_taken_as_returned() -> None:
    contacts = [{"kind": "phone", "value": "+201000000002"}]

    r, _ = run_card(changes_of(contacts=contacts), form=EXISTING)

    assert r.changes["contacts"] == contacts
