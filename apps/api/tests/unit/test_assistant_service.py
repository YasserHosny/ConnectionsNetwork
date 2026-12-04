"""draft_person: the shared prompt goes out, the checked draft comes back (spec 8.2, 8.3)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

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
    GatewayResult,
    PersonDraftRequest,
    PersonDraftResponse,
)
from connections_api.modules.assistant.service import INPUT_CHAR_BUDGET, draft_person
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
