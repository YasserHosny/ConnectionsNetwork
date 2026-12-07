"""Regrading a run's stored answers, and rebuilding its report, with no gateway calls."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from connections_api.modules.assistant.contract import Draft
from connections_api.modules.assistant.fields import FormState
from connections_api.modules.assistant.prompt import Vocabulary

from scripts.voice_add_trial import regrade, report
from scripts.voice_add_trial.cases import CASES_PATH, TurnCase
from scripts.voice_add_trial.grade import TurnGrade
from scripts.voice_add_trial.run import main as run_main
from scripts.voice_add_trial.tests.test_run import (
    CARD_OUTPUT,
    TRIAL_KEY,
    FakeClock,
    FakeGateway,
    cards_file,
    jpeg,
)

KARIM = {"changes": {"nameAr": "كريم"}, "reply": "علاقتك بيه إيه؟", "declined": []}


def run_trial(out: Path, fake: FakeGateway) -> dict[str, Any]:
    """A written-only haiku run against the fake gateway; returns results.json."""
    clock = FakeClock()
    code = run_main(
        ["--yes", "--out", str(out), "--matrix", "haiku"],
        transport=fake.transport,
        clock=clock,
        sleep=clock.sleep,
        environ={"AG_TRIAL_KEY": TRIAL_KEY},
    )
    assert code == 0
    return load(out / "results.json")


def load(path: Path) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return doc


def edited_cases(tmp_path: Path, **edits: dict[str, Any]) -> Path:
    """cases.yaml with some cases' keys replaced: edits={"3": {"say": ...}} and so on."""
    doc = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))
    for case in doc["cases"]:
        for key, value in edits.get(case["id"], {}).items():
            if key == "expect":
                case["expect"].update(value)
            else:
                case[key] = value
    path = tmp_path / "edited.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    return path


def row_of(results: dict[str, Any], case_id: str) -> dict[str, Any]:
    (row,) = [r for r in results["extraction"] if r["case_id"] == case_id]
    return row


def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """From here on, reaching any host, real or fake, fails the test."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("regrade tried to reach the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(httpx.Client, "send", refuse)


def test_regrade_after_changing_an_expectation_changes_the_grade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGateway()
    fake.output = KARIM
    before = run_trial(tmp_path, fake)
    assert row_of(before, "3")["grade"]["wrong"] == []
    report_before = (tmp_path / "report.md").read_text(encoding="utf-8")

    cases = edited_cases(tmp_path, **{"3": {"expect": {"nameAr": ["كريم سمير"]}}})
    calls = len(fake.requests)
    no_network(monkeypatch)
    assert regrade.main([str(tmp_path / "results.json"), "--cases", str(cases)]) == 0

    after = load(tmp_path / "results.json")
    assert row_of(after, "3")["grade"]["wrong"] == ["nameAr"]
    assert row_of(after, "3")["draft"] == row_of(before, "3")["draft"]
    assert (tmp_path / "report.md").read_text(encoding="utf-8") != report_before
    assert len(fake.requests) == calls
    # Case 4 starts from case 3's expected end state, so the model saw another start: say so.
    assert after["regraded"]["inputs_changed"] == ["4"]
    assert "4" in capsys.readouterr().err


def test_regrade_grades_from_the_start_the_model_saw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGateway()
    fake.output = {"changes": {}, "reply": "تمام.", "declined": []}
    before = run_trial(tmp_path, fake)
    cases = edited_cases(tmp_path, **{"3": {"expect": {"nameAr": ["كريم سمير"]}}})
    no_network(monkeypatch)
    regrade.main([str(tmp_path / "results.json"), "--cases", str(cases)])
    four = row_of(load(tmp_path / "results.json"), "4")
    # Graded from the stored start (nameAr كريم), the empty answer overwrote nothing.
    assert four["start"] == row_of(before, "4")["start"] and four["grade"]["overwritten"] == []


def test_a_changed_sentence_is_named_as_an_input_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_trial(tmp_path, FakeGateway())
    cases = edited_cases(tmp_path, **{"7": {"say": "رقمه صفر واحد."}})
    no_network(monkeypatch)
    regrade.main([str(tmp_path / "results.json"), "--cases", str(cases)])
    regraded = load(tmp_path / "results.json")["regraded"]
    assert regraded["inputs_changed"] == ["7"]
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "Inputs changed" in text and "رقمه" not in text


def test_regrade_with_the_same_cases_changes_no_grade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGateway()
    fake.output = KARIM
    before = run_trial(tmp_path, fake)
    no_network(monkeypatch)
    assert regrade.main([str(tmp_path / "results.json")]) == 0
    after = load(tmp_path / "results.json")
    assert after["extraction"] == before["extraction"]
    assert after["regraded"]["inputs_changed"] == [] and after["regraded"]["rows"] == len(
        before["extraction"]
    )


def test_regrade_recomputes_the_totals_of_failed_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGateway()
    fake.llm_error = (502, "provider_bad_output")
    before = run_trial(tmp_path, fake)
    cases = edited_cases(tmp_path, **{"3": {"expect": {"nameAr": "any"}}})
    no_network(monkeypatch)
    regrade.main([str(tmp_path / "results.json"), "--cases", str(cases)])
    old, new = row_of(before, "3"), row_of(load(tmp_path / "results.json"), "3")
    assert new["grade"] is None and new["fields_total"] == old["fields_total"] - 1


def test_rows_without_a_stored_draft_keep_their_grade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGateway()
    fake.output = KARIM
    run_trial(tmp_path, fake)
    path = tmp_path / "results.json"
    doc = load(path)
    for r in doc["extraction"]:
        del r["draft"]  # a results.json from before drafts were stored
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    cases = edited_cases(tmp_path, **{"3": {"expect": {"nameAr": ["كريم سمير"]}}})
    no_network(monkeypatch)
    assert regrade.main([str(path), "--cases", str(cases)]) == 0
    after = load(path)
    assert row_of(after, "3")["grade"]["wrong"] == []
    assert after["regraded"]["kept"] == len(doc["extraction"])
    assert "no stored draft" in capsys.readouterr().err


def test_a_case_missing_from_the_cases_file_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_trial(tmp_path, FakeGateway())
    path = tmp_path / "results.json"
    doc = load(path)
    doc["extraction"][0]["case_id"] = "99"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    no_network(monkeypatch)
    assert regrade.main([str(path)]) == 2
    assert "99" in capsys.readouterr().err
    assert load(path) == doc  # left as it was


def test_regrade_of_a_missing_file_exits_2(tmp_path: Path) -> None:
    assert regrade.main([str(tmp_path / "nothing.json")]) == 2


def test_report_main_rebuilds_the_report_next_to_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_trial(tmp_path, FakeGateway())
    first = (tmp_path / "report.md").read_text(encoding="utf-8")
    (tmp_path / "report.md").unlink()
    no_network(monkeypatch)
    assert report.main([str(tmp_path / "results.json")]) == 0
    assert (tmp_path / "report.md").read_text(encoding="utf-8") == first


def test_report_main_of_a_missing_or_broken_file_exits_2(tmp_path: Path) -> None:
    assert report.main([str(tmp_path / "nothing.json")]) == 2
    broken = tmp_path / "results.json"
    broken.write_text("{not json", encoding="utf-8")
    assert report.main([str(broken)]) == 2


def test_a_grading_exception_in_regrade_keeps_the_row_and_a_later_regrade_grades_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGateway()
    fake.output = KARIM
    run_trial(tmp_path, fake)
    path = tmp_path / "results.json"
    no_network(monkeypatch)
    real = regrade.grade_turn

    def broken(
        case: TurnCase, start: FormState, draft: Draft, vocabulary: Vocabulary, **kwargs: list[str]
    ) -> TurnGrade:
        if draft.changes:
            raise KeyError("secret")
        return real(case, start, draft, vocabulary, **kwargs)

    monkeypatch.setattr(regrade, "grade_turn", broken)
    assert regrade.main([str(path)]) == 0
    three = row_of(load(path), "3")
    assert three["grade"] is None and three["grade_error"] == "KeyError"
    assert three["failure"] == "model" and three["draft"]["changes"] == KARIM["changes"]
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "case 3: model failure (grade_error KeyError)" in text and "secret" not in text

    monkeypatch.setattr(regrade, "grade_turn", real)
    assert regrade.main([str(path)]) == 0
    three = row_of(load(path), "3")
    assert three["grade"] is not None and "grade_error" not in three
    assert three["failure"] is None


def test_a_case_added_since_the_run_is_unmeasured_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_trial(tmp_path, FakeGateway())
    doc = yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))
    doc["cases"].append(
        {"id": "added-1", "say": "ضيف منى.", "expect": {"nameAr": ["منى"]}, "declined": []}
    )
    doc["cases"].append({"id": "added-2", "say": "تمام.", "expect": {}, "declined": []})
    cases = tmp_path / "added.yaml"
    cases.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    path = tmp_path / "results.json"
    no_network(monkeypatch)
    assert regrade.main([str(path), "--cases", str(cases)]) == 0
    after = load(path)
    assert after["case_ids"] == [str(i) for i in range(1, 24)]  # the run's, unchanged
    assert after["regraded"]["added"] == ["added-1", "added-2"]
    assert after["regraded"]["unmeasured"] == ["added-1"]  # added-2 has nothing to grade
    rows = report.summarise(after).extraction.values()
    assert all("case added-1 added since the run" in (r.incomplete() or "") for r in rows)
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "Cases added since the run" in text
    assert "added-1" in capsys.readouterr().err


def test_a_case_removed_since_the_run_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_trial(tmp_path, FakeGateway())
    path = tmp_path / "results.json"
    doc = load(path)
    doc["case_ids"].append("99")  # planned, never run (no rows), and gone from the cases file
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    no_network(monkeypatch)
    assert regrade.main([str(path)]) == 0
    assert load(path)["regraded"]["removed"] == ["99"]
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "Cases removed since the run" in text and "99" in text


def test_regrade_refuses_while_a_run_holds_the_out_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_trial(tmp_path, FakeGateway())
    path = tmp_path / "results.json"
    before = path.read_text(encoding="utf-8")
    (tmp_path / ".run.lock").write_text('{"pid": 1}', encoding="utf-8")
    no_network(monkeypatch)
    assert regrade.main([str(path)]) == 2
    assert path.read_text(encoding="utf-8") == before and ".run.lock" in capsys.readouterr().err


# --- card rows ------------------------------------------------------------------------------------


def run_card_trial(out: Path, cards: Path, fake: FakeGateway) -> dict[str, Any]:
    clock = FakeClock()
    code = run_main(
        ["--yes", "--out", str(out), "--matrix", "haiku", "--cards", str(cards), "--cards-only"],
        transport=fake.transport,
        clock=clock,
        sleep=clock.sleep,
        environ={"AG_TRIAL_KEY": TRIAL_KEY},
    )
    assert code == 0
    return load(out / "results.json")


def edited_cards(cards: Path, name: str) -> Path:
    doc = yaml.safe_load(cards.read_text(encoding="utf-8"))
    doc["cases"][0]["expect"]["nameLatin"] = [name]
    cards.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    return cards


def test_card_rows_regrade_against_the_cards_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    cards = cards_file(tmp_path)
    fake = FakeGateway()
    fake.output = CARD_OUTPUT
    before = run_card_trial(out, cards, fake)
    assert row_of(before, "card-1")["grade"]["wrong"] == []
    calls = len(fake.requests)
    no_network(monkeypatch)

    # The voice cases file is not the cards file: without --cards the card rows cannot be graded.
    assert regrade.main([str(out / "results.json")]) == 2
    assert "--cards" in capsys.readouterr().err

    # An expectation the owner fixes after seeing the run: graded again, nothing sent.
    edited_cards(cards, "Karim S. Samir")
    assert regrade.main([str(out / "results.json"), "--cards", str(cards)]) == 0
    after = load(out / "results.json")
    assert row_of(after, "card-1")["grade"]["wrong"] == ["nameLatin"]
    assert row_of(after, "card-1")["draft"] == row_of(before, "card-1")["draft"]
    assert len(fake.requests) == calls
    # Only the expectation changed: the model saw the same photos and context.
    assert after["regraded"]["inputs_changed"] == []
    # A cards-only run never had the voice cases: they are not "added since the run".
    assert after["regraded"]["added"] == [] and after["regraded"]["unmeasured"] == []


def test_a_changed_photo_is_named_as_an_input_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    cards = cards_file(tmp_path)
    run_card_trial(out, cards, FakeGateway())
    (cards.parent / "front.jpg").write_bytes(jpeg(1000, 700))
    no_network(monkeypatch)
    regrade.main([str(out / "results.json"), "--cards", str(cards)])
    assert load(out / "results.json")["regraded"]["inputs_changed"] == ["card-1"]
