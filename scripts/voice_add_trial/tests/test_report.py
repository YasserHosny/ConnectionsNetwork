"""The trial report and the model pick (spec 9, steps 5-6), on hand-built results.json documents."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from scripts.voice_add_trial.report import pick, summarise, write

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
    assert p.choice == ("claude-sonnet-5-5", "low")
    assert "incomplete: 2 infra errors — re-run" in p.reason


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
    assert p.choice == ("claude-sonnet-5-5", "low")
    assert "1 turn not run" in p.reason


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


def test_report_never_prints_transcripts_or_replies(tmp_path: Path) -> None:
    marker = "PLANTED-TEXT-7f3a"
    doc = json.loads(json.dumps(R))
    for r in doc["extraction"]:
        r["reply"] = marker + "-reply"
        r["transcript"] = marker + "-transcript"
        if r["grade"] is not None:
            r["grade"]["reply"] = marker + "-grade-reply"
    for s in doc["speech"]:
        s["text"] = marker + "-speech"
    for b in doc["browser_speech"]:
        b["transcript"] = marker + "-browser"
        if r["error"] is not None:
            r["error"] = marker + " the model said something"
    text = write(doc, tmp_path).read_text(encoding="utf-8")
    assert marker not in text
