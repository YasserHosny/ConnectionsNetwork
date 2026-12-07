"""The trial report and the model pick (spec 9, steps 5-6), on hand-built results.json documents."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from scripts.voice_add_trial.report import pick, pick_cards, summarise, write

SETTINGS: dict[str, tuple[str, str | None]] = {
    "haiku": ("claude-haiku-4-5", None),
    "sonnet_low": ("claude-sonnet-5-5", "low"),
    "sonnet_medium": ("claude-sonnet-5-5", "medium"),
    "opus_low": ("claude-opus-5-5", "low"),
}
CASE_IDS = ("1", "2", "3", "4")
SOURCES = ("written", "browser")


def grade(
    case_id: str,
    *,
    correct: int = 4,
    total: int = 4,
    invented: tuple[str, ...] = (),
    overwritten: tuple[str, ...] = (),
    wrong: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "fields_total": total,
        "fields_correct": correct,
        "required_total": 1,
        "required_correct": 1,
        "invented": list(invented),
        "overwritten": list(overwritten),
        "new_skill_when_existing": [],
        "reply_ok": True,
        "dropped": [],
        "wrong": list(wrong),
    }


def row(
    case_id: str,
    model: str,
    effort: str | None,
    source: str,
    *,
    cost: str = "0.001",
    latency: float = 1.0,
    error: str | None = None,
    failure: str | None = None,
    total: int = 4,
    correct: int = 4,
    invented: tuple[str, ...] = (),
    overwritten: tuple[str, ...] = (),
    wrong: tuple[str, ...] = (),
    output_tokens: int | None = 300,
) -> dict[str, Any]:
    g = None
    if error is None:
        g = grade(
            case_id,
            correct=correct,
            total=total,
            invented=invented,
            overwritten=overwritten,
            wrong=wrong,
        )
    out: dict[str, Any] = {
        "case_id": case_id,
        "model": model,
        "effort": effort,
        "source": source,
        "grade": g,
        "fields_total": total,
        "required_total": 1,
        "cost_usd": "0" if error else cost,
        "latency_s": latency,
        "output_tokens": None if error else output_tokens,
        "truncated": error == "provider_truncated",
        "error": error,
        "failure": failure,
    }
    if failure == "model":
        out["billed"] = "unknown"
    return out


def setting_rows(
    name: str,
    *,
    sources: tuple[str, ...] = SOURCES,
    ok: bool = True,
    cost: str = "0.001",
    invented: int = 0,
    overwritten: int = 0,
    correct: int = 4,
    infra_errors: int = 0,
    model_errors: int = 0,
    **per_source: dict[str, Any],
) -> list[dict[str, Any]]:
    """Rows for one setting over every case and source; per-source dicts override the options."""
    model, effort = SETTINGS[name]
    rows = []
    for source in sources:
        o = {
            "cost": cost,
            "invented": invented,
            "overwritten": overwritten,
            "correct": correct if ok else 2,
            "infra_errors": infra_errors,
            "model_errors": model_errors,
        } | per_source.get(source, {})
        for i, case_id in enumerate(CASE_IDS):
            if i < o["infra_errors"]:
                rows.append(
                    row(case_id, model, effort, source, error="unreachable", failure="infra")
                )
                continue
            if i >= len(CASE_IDS) - o["model_errors"]:
                rows.append(
                    row(
                        case_id, model, effort, source, error="provider_bad_output", failure="model"
                    )
                )
                continue
            rows.append(
                row(
                    case_id,
                    model,
                    effort,
                    source,
                    cost=o["cost"],
                    latency=1.0 + i,
                    correct=o["correct"],
                    invented=("city",) if i < o["invented"] else (),
                    overwritten=("organization",) if i < o["overwritten"] else (),
                    wrong=("profession",) if o["correct"] < 4 else (),
                )
            )
    return rows


def results_doc(
    extraction: list[dict[str, Any]],
    *,
    sources: tuple[str, ...] = SOURCES,
    incomplete: bool = False,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    names = list(dict.fromkeys((r["model"], r["effort"]) for r in extraction))
    matrix = [
        {"name": n, "model": m, "effort": e} for n, (m, e) in SETTINGS.items() if (m, e) in names
    ]
    with_browser = "browser" in sources
    return {
        "started_at": "2026-11-28T10:00:00+00:00",
        "gateway": "http://127.0.0.1:8100",
        "prompt_sha256": "ab" * 32,
        "matrix": matrix,
        "sources": list(sources),
        "speech_providers": ["openai"],
        "incomplete": incomplete,
        "missing_transcripts": [] if with_browser else list(CASE_IDS),
        "extraction": extraction,
        "speech": [
            {
                "case_id": "1",
                "provider": "openai",
                "cer": 0.1,
                "seconds": 3.0,
                "cost_usd": "0.0003",
                "latency_s": 0.5,
                "error": None,
                "failure": None,
            },
            {
                "case_id": "2",
                "provider": "openai",
                "cer": 0.3,
                "seconds": 3.0,
                "cost_usd": "0.0003",
                "latency_s": 0.7,
                "error": None,
                "failure": None,
            },
        ],
        "browser_speech": ([{"case_id": c, "cer": 0.2} for c in CASE_IDS] if with_browser else []),
        "usage": usage,
    }


def results_where(**settings: dict[str, Any]) -> dict[str, Any]:
    return results_doc([r for name, opts in settings.items() for r in setting_rows(name, **opts)])


def results_where_only_written_passes() -> dict[str, Any]:
    return results_where(
        haiku=dict(browser=dict(correct=2)),
        sonnet_low=dict(cost="0.004", browser=dict(invented=1)),
    )


def all_fail() -> dict[str, Any]:
    return results_where(haiku=dict(invented=1), sonnet_low=dict(ok=False, cost="0.004"))


def incomplete_results() -> dict[str, Any]:
    doc = results_where(haiku=dict())
    doc["incomplete"] = True
    return doc


R = results_where(
    haiku=dict(invented=1),
    sonnet_low=dict(cost="0.004"),
    sonnet_medium=dict(cost="0.006", infra_errors=1),
    opus_low=dict(cost="0.02", model_errors=1),
) | {"usage": {"period": "2026-11", "settled_usd": 0.42, "reserved_usd": 0.05}}


# --- the brief's tests ----------------------------------------------------------------------------


def test_pick_is_cheapest_passing_on_browser() -> None:
    s = summarise(
        results_where(
            haiku=dict(invented=1),
            sonnet_low=dict(ok=True, cost="0.004"),
            opus_low=dict(ok=True, cost="0.02"),
        )
    )
    assert pick(s).choice == ("claude-sonnet-5-5", "low")


def test_no_browser_pass_but_written_pass_points_at_server_speech() -> None:
    p = pick(summarise(results_where_only_written_passes()))
    assert "server speech" in p.reason and p.choice is None


def test_nothing_passes() -> None:
    p = pick(summarise(all_fail()))
    assert p.choice is None
    assert "closest" in p.reason.lower()


def test_report_marks_incomplete_runs(tmp_path: Path) -> None:
    assert "Incomplete" in write(incomplete_results(), tmp_path).read_text(encoding="utf-8")
    assert "Incomplete" not in write(results_where(haiku={}), tmp_path).read_text(encoding="utf-8")


def test_report_is_stable(tmp_path: Path) -> None:
    first = write(R, tmp_path).read_text(encoding="utf-8")
    assert first == write(json.loads(json.dumps(R)), tmp_path).read_text(encoding="utf-8")


# --- accuracy -------------------------------------------------------------------------------------


def key(name: str, source: str = "browser") -> tuple[str, str | None, str]:
    return (*SETTINGS[name], source)


def test_model_failures_are_failed_turns_that_lower_accuracy() -> None:
    s = summarise(results_where(haiku=dict(model_errors=1)))
    r = s.extraction[key("haiku")]
    assert (r.fields_correct, r.fields_total) == (12, 16)
    assert (r.required_correct, r.required_total) == (3, 4)
    assert r.model_errors == 1 and r.infra_errors == 0
    assert r.field_accuracy == 0.75
    assert pick(s).choice is None  # 75% is below the bar


def test_infra_errors_are_left_out_of_accuracy_but_counted() -> None:
    r = summarise(results_where(haiku=dict(infra_errors=1))).extraction[key("haiku")]
    assert (r.fields_correct, r.fields_total) == (12, 12)
    assert r.infra_errors == 1 and r.turns == 4


def test_infra_errors_make_a_setting_ineligible() -> None:
    p = pick(
        summarise(
            results_where(
                haiku=dict(browser=dict(infra_errors=2)),
                sonnet_low=dict(cost="0.004"),
            )
        )
    )
    # The cheaper haiku was not measured whole: it might have been the pick, so hold it.
    assert p.choice is None
    assert "incomplete: 2 infra errors — re-run" in p.reason
    assert (
        "claude-sonnet-5-5 / low passes, but the cheaper claude-haiku-4-5 (no effort) was not "
        "measured whole — re-run before choosing"
    ) in p.reason


def test_a_more_expensive_incomplete_setting_does_not_hold_the_pick() -> None:
    p = pick(
        summarise(
            results_where(
                haiku=dict(),
                sonnet_low=dict(cost="0.004", browser=dict(infra_errors=2)),
            )
        )
    )
    assert p.choice == ("claude-haiku-4-5", None)
    assert "claude-sonnet-5-5 / low (incomplete: 2 infra errors — re-run)" in p.reason


def test_an_unmeasured_cheaper_setting_holds_the_pick_by_matrix_order() -> None:
    # haiku's browser rows never ran (no cost to compare): it comes first in the matrix.
    doc = results_where(haiku=dict(sources=("written",)), sonnet_low=dict(cost="0.004"))
    p = pick(summarise(doc))
    assert p.choice is None
    assert "the cheaper claude-haiku-4-5 (no effort) was not measured whole" in p.reason


def test_the_written_only_pick_holds_for_a_cheaper_incomplete_setting() -> None:
    rows = [
        *setting_rows("haiku", sources=("written",), infra_errors=1),
        *setting_rows("sonnet_low", sources=("written",), cost="0.004"),
    ]
    p = pick(summarise(results_doc(rows, sources=("written",))))
    assert p.choice is None and "no recordings" in p.reason.lower()
    assert "the cheaper claude-haiku-4-5 (no effort) was not measured whole" in p.reason
    rows = [
        *setting_rows("haiku", sources=("written",)),
        *setting_rows("sonnet_low", sources=("written",), cost="0.004", infra_errors=1),
    ]
    assert pick(summarise(results_doc(rows, sources=("written",)))).choice == (
        "claude-haiku-4-5",
        None,
    )


def test_infra_errors_alone_never_give_a_pick() -> None:
    p = pick(summarise(results_where(haiku=dict(browser=dict(infra_errors=1)))))
    assert p.choice is None
    assert "incomplete: 1 infra error — re-run" in p.reason


def test_infra_errors_on_written_rows_block_the_server_speech_advice() -> None:
    doc = results_where(haiku=dict(browser=dict(correct=2), written=dict(infra_errors=1)))
    p = pick(summarise(doc))
    assert p.choice is None and "try server speech" not in p.reason


def test_accuracy_is_micro_averaged_and_a_zero_total_turn_adds_nothing() -> None:
    m, e = SETTINGS["haiku"]
    rows = [
        row("1", m, e, "browser", correct=4, total=4),
        row("2", m, e, "browser", correct=0, total=0),  # like case 16: nothing to fill
        row("3", m, e, "browser", correct=1, total=2, wrong=("city",)),
    ]
    r = summarise(results_doc(rows)).extraction[key("haiku")]
    assert (r.fields_correct, r.fields_total) == (5, 6)
    assert r.field_accuracy == 5 / 6  # not the per-turn mean, (1 + 0.5) / 2


def test_exactly_ninety_percent_passes() -> None:
    m, e = SETTINGS["haiku"]
    rows = [row(c, m, e, "browser", correct=9, total=10, wrong=("city",)) for c in CASE_IDS]
    assert pick(summarise(results_doc(rows))).choice == ("claude-haiku-4-5", None)


# --- cost and latency -----------------------------------------------------------------------------


def test_cost_per_case_is_the_mean_over_successful_rows() -> None:
    m, e = SETTINGS["haiku"]
    rows = [
        row("1", m, e, "browser", cost="0.002"),
        row("2", m, e, "browser", cost="0.004"),
        row("3", m, e, "browser", error="provider_bad_output", failure="model"),
    ]
    r = summarise(results_doc(rows)).extraction[key("haiku")]
    assert r.cost_per_case == Decimal("0.003")


def test_latency_percentiles_are_nearest_rank_over_successful_rows() -> None:
    m, e = SETTINGS["haiku"]
    rows = [row(str(i), m, e, "browser", latency=float(i)) for i in range(1, 11)]
    rows.append(row("11", m, e, "browser", latency=99.0, error="timeout", failure="infra"))
    r = summarise(results_doc(rows)).extraction[key("haiku")]
    assert (r.p50_s, r.p95_s) == (5.0, 10.0)


def test_ties_go_to_the_lower_effort_then_the_model_id() -> None:
    p = pick(summarise(results_where(sonnet_medium=dict(), sonnet_low=dict(), haiku=dict())))
    assert p.choice == ("claude-haiku-4-5", None)
    p = pick(summarise(results_where(sonnet_medium=dict(), sonnet_low=dict())))
    assert p.choice == ("claude-sonnet-5-5", "low")


# --- the no-recordings path, coverage and speech --------------------------------------------------


def test_without_browser_rows_the_pick_is_on_written_with_a_no_recordings_note() -> None:
    rows = [
        r
        for name, cost in (("haiku", "0.002"), ("sonnet_low", "0.001"))
        for r in setting_rows(name, sources=("written",), cost=cost)
    ]
    p = pick(summarise(results_doc(rows, sources=("written",))))
    assert p.choice == ("claude-sonnet-5-5", "low")
    assert "no recordings" in p.reason.lower()


def test_a_setting_with_turns_not_run_is_ineligible() -> None:
    doc = results_where(haiku=dict(), sonnet_low=dict(cost="0.004"))
    doc["extraction"] = [
        r
        for r in doc["extraction"]
        if not (r["model"] == "claude-haiku-4-5" and r["case_id"] == "4")
    ]
    doc["incomplete"] = True
    p = pick(summarise(doc))
    assert p.choice is None  # the cheaper haiku is incomplete
    assert "1 turn not run" in p.reason and "the cheaper claude-haiku-4-5" in p.reason


def test_speech_rows_per_provider_and_the_browser_row() -> None:
    s = summarise(R)
    openai = s.speech["openai"]
    assert openai.mean_cer == 0.2 and openai.calls == 2 and openai.errors == 0
    assert openai.cost_per_minute == Decimal("0.006")  # 0.0006 / 6 s x 60
    assert openai.p50_s == 0.5
    assert s.browser_cer == 0.2 and s.browser_cases == 4


# --- the report -----------------------------------------------------------------------------------


def test_report_shows_the_tables_the_pick_and_fixed_decimals(tmp_path: Path) -> None:
    text = write(R, tmp_path).read_text(encoding="utf-8")
    assert "ab" * 32 in text and "2026-11-28" in text
    assert "## Extraction" in text and "## Speech" in text and "## Pick" in text
    assert "claude-sonnet-5-5 / low" in text.split("## Pick")[1]
    assert "100.0%" in text and "0.0040" in text and "2.00" in text and "4.00" in text
    assert "0.0060" in text  # the speech cost per minute


def test_report_lists_failing_cases_by_field_name(tmp_path: Path) -> None:
    text = write(R, tmp_path).read_text(encoding="utf-8")
    failing = text.split("## Failing cases")[1].split("\n## ")[0]
    assert "case 1: invented city" in failing
    assert "case 4: model failure (provider_bad_output)" in failing
    assert "case 1: infra error (unreachable)" in failing


def test_report_shows_the_true_total_spend_from_usage(tmp_path: Path) -> None:
    text = write(R, tmp_path).read_text(encoding="utf-8")
    assert "0.4200" in text and "0.0500" in text and "0.4700" in text
    assert "true total" in text


def test_report_without_usage_says_so(tmp_path: Path) -> None:
    text = write(results_where(haiku={}), tmp_path).read_text(encoding="utf-8")
    assert "true total" not in text and "No usage" in text


def test_report_never_prints_transcripts_replies_or_drafts(tmp_path: Path) -> None:
    marker = "PLANTED-TEXT-7f3a"
    doc = json.loads(json.dumps(R))
    for r in doc["extraction"]:
        r["reply"] = marker + "-reply"
        r["transcript"] = marker + "-transcript"
        r["draft"] = {
            "changes": {"nameAr": marker + "-name", "skills": [{"label": marker + "-skill"}]},
            "reply": marker + "-draft-reply",
            "declined": [marker + "-declined"],
            "new_skills": [marker + "-new-skill"],
            "dropped": [marker + "-dropped"],
        }
        r["start"] = {"nameAr": marker + "-start"}
        r["start_declined"] = [marker + "-start-declined"]
        r["input_sha256"] = marker + "-hash"
        if r["grade"] is not None:
            r["grade"]["reply"] = marker + "-grade-reply"
        if r["error"] is not None:
            r["error"] = marker + " the model said something"
    for s in doc["speech"]:
        s["text"] = marker + "-speech"
    for b in doc["browser_speech"]:
        b["transcript"] = marker + "-browser"
    doc["regraded"] = {"at": "2026-11-29T10:00:00+00:00", "inputs_changed": ["1"], "rows": 1}
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    assert marker not in text
    assert "model failure (error)" in text  # a planted error is shown as "error", not as text


# --- browser coverage, server speech and the output cap -------------------------------------------


def uncovered_doc(*, with_items: list[str] | None) -> dict[str, Any]:
    """haiku passes everywhere, but cases 3 and 4 have no browser transcript."""
    doc = results_where(haiku=dict())
    doc["extraction"] = [
        r for r in doc["extraction"] if not (r["source"] == "browser" and r["case_id"] in "34")
    ]
    doc["missing_transcripts"] = ["3", "4"]
    doc["browser_speech"] = [b for b in doc["browser_speech"] if b["case_id"] in "12"]
    if with_items is not None:
        doc["cases_with_items"] = with_items
    return doc


def test_no_browser_pick_while_a_case_with_items_has_no_transcript() -> None:
    p = pick(summarise(uncovered_doc(with_items=list(CASE_IDS))))
    assert p.choice is None
    assert p.reason.startswith(
        "2 cases have no browser transcript — re-record them, or try server speech"
    )
    assert "3, 4" in p.reason
    # The written rows are shown as information only, naming the model setting to use.
    assert "On written text only (information, not a pick)" in p.reason
    assert "claude-haiku-4-5 (no effort)" in p.reason


def test_a_missing_transcript_for_a_case_with_nothing_to_grade_does_not_block_the_pick() -> None:
    p = pick(summarise(uncovered_doc(with_items=["1", "2"])))
    assert p.choice == ("claude-haiku-4-5", None)


def test_without_cases_with_items_the_written_rows_tell_which_cases_count() -> None:
    doc = uncovered_doc(with_items=None)
    assert pick(summarise(doc)).choice is None
    for r in doc["extraction"]:
        if r["case_id"] in "34":
            r["fields_total"] = 0
            r["grade"] = r["grade"] and r["grade"] | {"fields_total": 0, "fields_correct": 0}
    assert pick(summarise(doc)).choice == ("claude-haiku-4-5", None)


def test_try_server_speech_names_the_written_setting_to_use_with_it() -> None:
    p = pick(summarise(results_where_only_written_passes()))
    assert p.choice is None and "try server speech" in p.reason
    assert "with claude-haiku-4-5 (no effort) as the model setting" in p.reason


def test_failing_browser_cases_show_their_browser_cer(tmp_path: Path) -> None:
    doc = results_where(haiku=dict(invented=1), sonnet_low=dict(cost="0.004"))
    for b in doc["browser_speech"]:
        b["cer"] = {"1": 0.35}.get(b["case_id"], 0.05)
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    failing = text.split("## Failing cases")[1].split("\n## ")[0]
    browser = failing.split("### claude-haiku-4-5 (no effort), browser")[1].split("###")[0]
    written = failing.split("### claude-haiku-4-5 (no effort), written")[1].split("###")[0]
    assert "- case 1 (browser CER 35.0%): invented city" in browser
    assert "- case 1: invented city" in written and "CER" not in written


def test_report_shows_truncations_and_the_most_output_tokens_per_setting(tmp_path: Path) -> None:
    m, e = SETTINGS["sonnet_low"]
    rows = [
        row("1", m, e, "browser", output_tokens=900),
        row("2", m, e, "browser", output_tokens=2400),
        row("3", m, e, "browser", error="provider_truncated", failure="model"),
    ]
    doc = results_doc(rows)
    s = summarise(doc)
    r = s.extraction[key("sonnet_low")]
    assert (r.max_output_tokens, r.truncated) == (2400, 1)
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    assert "Max output tokens" in text and "Truncated" in text
    assert "| 2400 |" in text


def test_the_readme_quotes_the_report_and_names_the_next_steps() -> None:
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    reason = pick(summarise(uncovered_doc(with_items=list(CASE_IDS)))).reason
    quoted = "cases have no browser transcript — re-record them, or try server speech"
    assert quoted in reason and quoted in readme
    assert "try server speech" in readme and "--speech openai --matrix haiku --out" in readme
    assert "Cases 6, 12 and 13" in readme and "provider_unavailable" in readme
    assert "scripts.voice_add_trial.regrade" in readme and "Max output tokens" in readme


def test_an_incomplete_report_says_what_stopped_the_run(tmp_path: Path) -> None:
    doc = incomplete_results() | {
        "stopped": {"reason": "repeated_error", "code": "provider_unavailable"}
    }
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    assert "provider_unavailable 5 times in a row" in text
    doc["stopped"] = {"reason": "repeated_error", "code": "PLANTED text with spaces"}
    assert "PLANTED" not in write(doc, tmp_path).read_text(encoding="utf-8")


# --- review fixes: planned sources, added cases, re-run first, reply failures ---------------------


def test_browser_planned_but_no_browser_row_gives_no_written_pick() -> None:
    doc = results_where(haiku=dict(sources=("written",)))
    doc["planned_sources"] = ["written", "browser"]
    doc["planned_browser_cases"] = list(CASE_IDS)
    p = pick(summarise(doc))
    assert p.choice is None and "no recordings" not in p.reason.lower()
    assert "browser extraction planned but not run — re-run" in p.reason
    # A setting of the matrix with no browser row at all is named too.
    doc = results_where(haiku=dict(), sonnet_low=dict(cost="0.0001", sources=("written",)))
    s = summarise(doc)
    assert s.extraction[key("sonnet_low")].turns == 0
    p = pick(s)
    assert p.choice == ("claude-haiku-4-5", None)
    assert "claude-sonnet-5-5 / low (browser extraction planned but not run — re-run)" in p.reason


def test_a_written_only_plan_still_picks_on_written_text() -> None:
    rows = setting_rows("haiku", sources=("written",))
    doc = results_doc(rows, sources=("written",)) | {"planned_sources": ["written"]}
    doc["planned_browser_cases"] = []
    p = pick(summarise(doc))
    assert p.choice == ("claude-haiku-4-5", None) and "no recordings" in p.reason.lower()


def test_cases_added_since_the_run_make_every_setting_ineligible(tmp_path: Path) -> None:
    doc = results_where(haiku=dict())
    assert pick(summarise(doc)).choice == ("claude-haiku-4-5", None)
    doc["regraded"] = {"at": "2026-11-29T10:00:00+00:00", "added": ["5"], "unmeasured": ["5"]}
    s = summarise(doc)
    for r in s.extraction.values():
        assert r.not_run == 1 and "case 5 added since the run" in (r.incomplete() or "")
    p = pick(s)
    assert p.choice is None and "case 5 added since the run" in p.reason
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    assert "Cases added since the run" in text and "5" in text.split("Cases added")[1]


def test_infra_errors_lead_the_reason_with_a_re_run_not_server_speech() -> None:
    p = pick(summarise(results_where(haiku=dict(browser=dict(infra_errors=1)))))
    assert p.choice is None
    assert p.reason.startswith("The browser comparison is incomplete — re-run")
    assert "server speech" not in p.reason
    # A complete browser comparison that fails on quality still points at server speech.
    assert "try server speech" in pick(summarise(results_where_only_written_passes())).reason


def test_failing_cases_list_reply_only_failures_by_name(tmp_path: Path) -> None:
    doc = results_where(haiku=dict())
    m, e = SETTINGS["haiku"]
    for r in doc["extraction"]:
        if r["case_id"] == "2" and r["source"] == "browser":
            r["grade"] |= {"reply_ok": False, "reply_not_asked": ["phone"]}
            r["grade"]["reply_asked_wrongly"] = ["strength"]
        if r["case_id"] == "3" and r["source"] == "written":
            r["grade"]["reply_ok"] = False  # an older grade: no names
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    failing = text.split("## Failing cases")[1].split("\n## ")[0]
    assert "every turn was right" not in failing
    assert (
        "- case 2 (browser CER 20.0%): reply did not ask phone; "
        "reply asked when it shouldn't strength" in failing
    )
    assert "- case 3: reply did not ask / asked when it shouldn't" in failing
    assert m in failing and e is None


def test_failing_cases_name_a_reply_that_did_not_quote_its_guess(tmp_path: Path) -> None:
    doc = results_where(haiku=dict())
    for r in doc["extraction"]:
        if r["case_id"] == "2" and r["source"] == "written":
            r["grade"] |= {"reply_ok": False, "reply_not_quoted": True}
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    failing = text.split("## Failing cases")[1].split("\n## ")[0]
    assert "- case 2: reply did not quote the guessed spelling" in failing
    assert "did not ask / asked" not in failing


# --- card rows: their own table and their own pick ------------------------------------------------


def card_results(**settings: dict[str, Any]) -> dict[str, Any]:
    """A cards-only run: rows of source `card` over the four case ids, no voice rows."""
    rows = [
        r for name, opts in settings.items() for r in setting_rows(name, sources=("card",), **opts)
    ]
    doc = results_doc(rows, sources=("card",))
    doc |= {"planned_card_cases": list(CASE_IDS), "planned_sources": ["card"], "case_ids": []}
    doc["card_prompt_sha256"] = "cd" * 32
    return doc


def test_card_rows_get_their_own_table_and_pick(tmp_path: Path) -> None:
    doc = card_results(haiku=dict(correct=2), sonnet_low=dict(cost="0.004"))
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    assert "## Card extraction" in text and "## Card pick" in text
    assert "## Extraction" not in text.replace("## Card extraction", "")
    assert "## Pick" not in text.replace("## Card pick", "")
    assert "Card prompt: `" + "cd" * 32 in text
    chosen = pick_cards(summarise(doc))
    assert chosen.choice == SETTINGS["sonnet_low"] and "on cards" in chosen.reason


def test_the_cheapest_passing_setting_wins_the_card_pick() -> None:
    doc = card_results(haiku=dict(), sonnet_low=dict(cost="0.004"))
    assert pick_cards(summarise(doc)).choice == SETTINGS["haiku"]


def test_an_invented_field_fails_a_card_setting() -> None:
    doc = card_results(haiku=dict(invented=1), sonnet_low=dict(cost="0.004"))
    assert pick_cards(summarise(doc)).choice == SETTINGS["sonnet_low"]


def test_a_card_setting_with_turns_not_run_is_not_eligible() -> None:
    doc = card_results(haiku=dict(), sonnet_low=dict(cost="0.004"))
    doc["planned_card_cases"] = [*CASE_IDS, "5"]  # a fifth card was planned and never run
    chosen = pick_cards(summarise(doc))
    assert chosen.choice is None and "re-run" in chosen.reason


def test_voice_rows_and_card_rows_are_picked_apart(tmp_path: Path) -> None:
    voice = results_where(haiku=dict(), sonnet_low=dict(cost="0.004"))
    cards = card_results(haiku=dict(correct=2), sonnet_low=dict(cost="0.004"))
    voice["extraction"] += cards["extraction"]
    voice["planned_sources"] = ["written", "browser", "card"]
    voice["planned_card_cases"] = list(CASE_IDS)
    summary = summarise(voice)
    assert pick(summary).choice == SETTINGS["haiku"]
    assert pick_cards(summary).choice == SETTINGS["sonnet_low"]
    text = write(voice, tmp_path).read_text(encoding="utf-8")
    assert "## Extraction" in text and "## Card extraction" in text


def test_a_run_without_cards_has_no_card_sections(tmp_path: Path) -> None:
    text = write(results_where(haiku=dict()), tmp_path).read_text(encoding="utf-8")
    assert "Card" not in text


def test_a_voice_case_added_since_the_run_does_not_hold_the_card_pick() -> None:
    doc = card_results(haiku=dict(), sonnet_low=dict(cost="0.004"))
    doc["regraded"] = {"added": ["24"], "unmeasured": ["24"], "removed": [], "inputs_changed": []}
    summary = summarise(doc)
    assert pick_cards(summary).choice == SETTINGS["haiku"]
    assert all(r.not_run == 0 for r in summary.extraction.values())


def test_a_voice_case_added_since_the_run_still_holds_the_voice_pick() -> None:
    doc = results_where(haiku=dict())
    doc["regraded"] = {"added": ["24"], "unmeasured": ["24"], "removed": [], "inputs_changed": []}
    assert pick(summarise(doc)).choice is None
