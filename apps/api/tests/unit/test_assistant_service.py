"""draft_person: the shared prompt goes out, the checked draft comes back (spec 8.2, 8.3)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from connections_api.modules.assistant.fields import FormState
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
from connections_api.modules.assistant.service import draft_person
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
