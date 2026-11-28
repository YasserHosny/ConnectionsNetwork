"""The trial report and the model pick (spec 9, steps 5-6), from a results.json document (run.py).

    summarise(results) -> Summary   one row per (model, effort, source), one per speech provider
    pick(summary) -> Pick           the Global Constraints pick rule
    write(results, out_dir) -> Path report.md, stable for a given results.json

Rebuild report.md from a results.json at no cost (it goes next to the file):

    uv run --project apps/api python -m scripts.voice_add_trial.report \
        scripts/voice_add_trial/out/results.json

How the numbers are made:
- accuracy is micro-averaged: Σcorrect / Σtotal over the turns, positive items only (grade.py),
  so a turn with nothing to fill (total 0) adds nothing;
- a model failure (`failure: "model"`) is a failed turn: its `fields_total` and `required_total`
  join the denominators with nothing correct, and its reply counts as not ok;
- an infra failure (`failure: "infra"`) is left out of every number but the error count, and makes
  its setting ineligible for the pick (it was not measured whole); so does a turn not run at all;
- cost per case is the mean `cost_usd` of the successful rows; latency p50 / p95 are nearest-rank
  over the successful rows; max output tokens is the most a successful row used (thinking
  included), and truncated counts the answers cut off at the output cap.

The pick: the cheapest setting (mean cost per case on browser rows) with invented = 0,
overwritten = 0 and field accuracy >= 90% on browser rows; ties go to the lower effort, then the
model id. Only when every case with graded items (`cases_with_items`) has a browser transcript:
otherwise there is no browser pick, and the written rows are shown as information only. Nothing
passing on browser rows but something on written rows means: try server speech, with that
written setting as the model. With no browser rows at all, the pick is made on written rows, with
a "no recordings" note. A failing browser case is listed with its browser CER, so a speech
failure can be told from a model one.

The report prints counts, field names, case ids, gateway error codes and per-case error rates
only: never a transcript, a model reply or any other answer text. results.json keeps each row's
parsed answer (`draft`) for regrade.py; the report reads nothing from it.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

WRITTEN, BROWSER = "written", "browser"
SOURCE_ORDER = {WRITTEN: 0, BROWSER: 1}
EFFORT_RANK: dict[str | None, int] = {None: 0, "low": 1, "medium": 2, "high": 3}
# Field accuracy >= 90%, compared exactly in integers: correct * 10 >= total * 9.
PASS_NUMERATOR, PASS_DENOMINATOR = 9, 10
_CODE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")

Key = tuple[str, str | None, str]  # (model, effort, source)
Setting = tuple[str, str | None]  # (model, effort)


# --- the summary ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class FailingCase:
    """One turn that lost points or failed: field names and a gateway code only."""

    case_id: str
    invented: tuple[str, ...] = ()
    overwritten: tuple[str, ...] = ()
    wrong: tuple[str, ...] = ()
    failure: str | None = None  # "model" or "infra"
    error: str | None = None  # the gateway's code
    cer: float | None = None  # the case's browser CER, on a browser row


@dataclass(frozen=True)
class ExtractionRow:
    model: str
    effort: str | None
    source: str
    turns: int  # rows run, errors included
    not_run: int  # turns the run should have made for this source but did not
    fields_correct: int
    fields_total: int
    required_correct: int
    required_total: int
    invented: int  # fields
    overwritten: int
    new_skill_when_existing: int
    reply_ok: int
    reply_graded: int  # successful turns plus model failures
    cost_per_case: Decimal | None
    p50_s: float | None
    p95_s: float | None
    model_errors: int
    infra_errors: int
    failing: tuple[FailingCase, ...]
    max_output_tokens: int | None = None  # the most a successful row used
    truncated: int = 0  # answers cut off at the output cap (model errors too)

    @property
    def setting(self) -> Setting:
        return (self.model, self.effort)

    @property
    def field_accuracy(self) -> float | None:
        return self.fields_correct / self.fields_total if self.fields_total else None

    @property
    def required_accuracy(self) -> float | None:
        return self.required_correct / self.required_total if self.required_total else None

    @property
    def reply_ok_rate(self) -> float | None:
        return self.reply_ok / self.reply_graded if self.reply_graded else None

    def incomplete(self) -> str | None:
        """Why this row was not measured whole, or None."""
        parts = []
        if self.infra_errors:
            parts.append(_plural(self.infra_errors, "infra error"))
        if self.not_run:
            parts.append(_plural(self.not_run, "turn") + " not run")
        return f"incomplete: {', '.join(parts)} — re-run" if parts else None

    def problems(self) -> list[str]:
        """What keeps this row from passing the pick rule (empty when it passes)."""
        out = []
        if (why := self.incomplete()) is not None:
            out.append(why)
        if self.invented:
            out.append(f"invented {self.invented}")
        if self.overwritten:
            out.append(f"overwritten {self.overwritten}")
        if self.fields_total == 0:
            out.append("no graded fields")
        elif self.fields_correct * PASS_DENOMINATOR < self.fields_total * PASS_NUMERATOR:
            out.append(f"field accuracy {_pct(self.field_accuracy)} (needs 90.0%)")
        return out


@dataclass(frozen=True)
class SpeechRow:
    provider: str
    calls: int
    errors: int
    mean_cer: float | None
    cost_per_minute: Decimal | None
    p50_s: float | None


@dataclass(frozen=True)
class Summary:
    extraction: dict[Key, ExtractionRow]
    speech: dict[str, SpeechRow]
    browser_cer: float | None
    browser_cases: int
    has_browser: bool
    # Cases with graded items and no browser transcript: while there are any, no browser pick.
    uncovered: tuple[str, ...] = ()


@dataclass(frozen=True)
class Pick:
    choice: Setting | None
    reason: str


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _code(error: object) -> str:
    """A gateway error code as printed: anything that is not a plain code is shown as "error"."""
    return error if isinstance(error, str) and _CODE.fullmatch(error) else "error"


def nearest_rank(values: Sequence[float], percent: int) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(percent / 100 * len(ordered))) - 1]


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _expected_turns(results: Mapping[str, Any]) -> dict[str, int] | None:
    """Turns per setting a whole run makes, per source; None when results.json cannot tell."""
    if "browser_speech" not in results or "missing_transcripts" not in results:
        return None
    browser = len(results["browser_speech"])
    return {WRITTEN: browser + len(results["missing_transcripts"]), BROWSER: browser}


def _kind(r: Mapping[str, Any]) -> str:
    """The row's kind: ok (graded), model (a failed turn) or infra (not measured)."""
    if r.get("error") is None and r.get("grade") is not None:
        return "ok"
    return "model" if r.get("failure") == "model" else "infra"


def _failing_case(r: Mapping[str, Any], kind: str, cer: float | None) -> FailingCase | None:
    case_id = str(r["case_id"])
    if kind != "ok":
        error = _code(r.get("error"))
        if r.get("error") is None and r.get("grade_error") is not None:
            error = f"grade_error {_code(r.get('grade_error'))}"  # the grader failed, not the call
        return FailingCase(case_id, failure=kind, error=error, cer=cer)
    g = r["grade"]
    if not (g["invented"] or g["overwritten"] or g["wrong"]):
        return None
    return FailingCase(
        case_id,
        invented=tuple(g["invented"]),
        overwritten=tuple(g["overwritten"]),
        wrong=tuple(g["wrong"]),
        cer=cer,
    )


def _tokens(r: Mapping[str, Any]) -> int | None:
    value = r.get("output_tokens")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _extraction_row(
    key: Key,
    rows: Sequence[Mapping[str, Any]],
    expected: int | None,
    cer_of: Mapping[str, float],
) -> ExtractionRow:
    model, effort, source = key
    kinds = [_kind(r) for r in rows]
    ok = [r for r, k in zip(rows, kinds, strict=True) if k == "ok"]
    model_failed = [r for r, k in zip(rows, kinds, strict=True) if k == "model"]
    grades = [r["grade"] for r in ok]
    costs = [Decimal(str(r["cost_usd"])) for r in ok]
    latencies = [float(r["latency_s"]) for r in ok if r.get("latency_s") is not None]
    failing = [
        f
        for r, k in zip(rows, kinds, strict=True)
        if (f := _failing_case(r, k, cer_of.get(str(r["case_id"])) if source == BROWSER else None))
        is not None
    ]
    tokens = [t for r in ok if (t := _tokens(r)) is not None]

    return ExtractionRow(
        model=model,
        effort=effort,
        source=source,
        turns=len(rows),
        not_run=max(0, expected - len(rows)) if expected is not None else 0,
        fields_correct=sum(g["fields_correct"] for g in grades),
        fields_total=sum(g["fields_total"] for g in grades)
        + sum(int(r.get("fields_total", 0)) for r in model_failed),
        required_correct=sum(g["required_correct"] for g in grades),
        required_total=sum(g["required_total"] for g in grades)
        + sum(int(r.get("required_total", 0)) for r in model_failed),
        invented=sum(len(g["invented"]) for g in grades),
        overwritten=sum(len(g["overwritten"]) for g in grades),
        new_skill_when_existing=sum(len(g["new_skill_when_existing"]) for g in grades),
        reply_ok=sum(bool(g["reply_ok"]) for g in grades),
        reply_graded=len(grades) + len(model_failed),
        cost_per_case=sum(costs, Decimal(0)) / len(costs) if costs else None,
        p50_s=nearest_rank(latencies, 50),
        p95_s=nearest_rank(latencies, 95),
        model_errors=len(model_failed),
        infra_errors=kinds.count("infra"),
        failing=tuple(failing),
        max_output_tokens=max(tokens) if tokens else None,
        truncated=sum(
            r.get("truncated") is True or r.get("error") == "provider_truncated" for r in rows
        ),
    )


def _uncovered(results: Mapping[str, Any]) -> tuple[str, ...]:
    """Cases with graded items and no browser transcript, in the run's order.

    The items come from `cases_with_items`; a results.json without it counts every case but those
    whose written rows show nothing to grade.
    """
    missing = [str(c) for c in results.get("missing_transcripts") or []]
    with_items = results.get("cases_with_items")
    if isinstance(with_items, list):
        counted = {str(c) for c in with_items}
        return tuple(c for c in missing if c in counted)
    nothing = {
        str(r["case_id"])
        for r in results.get("extraction") or []
        if r.get("source") == WRITTEN and r.get("fields_total") == 0
    }
    return tuple(c for c in missing if c not in nothing)


def summarise(results: Mapping[str, Any]) -> Summary:
    """The report's rows: extraction per (model, effort, source), speech per provider."""
    order = {(m["model"], m["effort"]): i for i, m in enumerate(results.get("matrix") or [])}
    groups: dict[Key, list[Mapping[str, Any]]] = {}
    for r in results.get("extraction") or []:
        groups.setdefault((r["model"], r["effort"], r["source"]), []).append(r)
    keys = sorted(
        groups,
        key=lambda k: (
            SOURCE_ORDER.get(k[2], len(SOURCE_ORDER)),
            k[2],
            order.get((k[0], k[1]), len(order)),
            k[0],
            EFFORT_RANK.get(k[1], len(EFFORT_RANK)),
        ),
    )
    expected = _expected_turns(results)
    cer_of = {
        str(b["case_id"]): float(b["cer"])
        for b in results.get("browser_speech") or []
        if b.get("cer") is not None
    }
    extraction = {
        k: _extraction_row(k, groups[k], None if expected is None else expected.get(k[2]), cer_of)
        for k in keys
    }

    by_provider: dict[str, list[Mapping[str, Any]]] = {}
    for s in results.get("speech") or []:
        by_provider.setdefault(str(s["provider"]), []).append(s)
    speech = {}
    for provider in sorted(by_provider):
        rows = by_provider[provider]
        ok = [s for s in rows if s.get("error") is None and s.get("cer") is not None]
        timed = [s for s in ok if s.get("seconds")]
        seconds = sum(Decimal(str(s["seconds"])) for s in timed)
        cost = sum((Decimal(str(s["cost_usd"])) for s in timed), Decimal(0))
        speech[provider] = SpeechRow(
            provider=provider,
            calls=len(rows),
            errors=len(rows) - len(ok),
            mean_cer=_mean([float(s["cer"]) for s in ok]),
            cost_per_minute=cost / seconds * 60 if seconds else None,
            p50_s=nearest_rank([float(s["latency_s"]) for s in ok if s.get("latency_s")], 50),
        )

    browser = [float(b["cer"]) for b in results.get("browser_speech") or []]
    return Summary(
        extraction=extraction,
        speech=speech,
        browser_cer=_mean(browser),
        browser_cases=len(browser),
        has_browser=any(k[2] == BROWSER for k in extraction),
        uncovered=_uncovered(results),
    )


# --- the pick -------------------------------------------------------------------------------------


def label(setting: Setting) -> str:
    model, effort = setting
    return f"{model} / {effort}" if effort else f"{model} (no effort)"


def _cheapest_first(rows: Iterable[ExtractionRow]) -> list[ExtractionRow]:
    return sorted(
        rows,
        key=lambda r: (
            r.cost_per_case is None,
            r.cost_per_case or Decimal(0),
            EFFORT_RANK.get(r.effort, len(EFFORT_RANK)),
            r.model,
        ),
    )


def _closest(rows: Sequence[ExtractionRow]) -> ExtractionRow:
    """The row nearest to passing: fewest problems, then the best accuracy, then the cheapest."""
    ranked = _cheapest_first(rows)
    return min(ranked, key=lambda r: (len(r.problems()), -(r.field_accuracy or 0.0)))


def _cost(r: ExtractionRow) -> str:
    return "no successful call" if r.cost_per_case is None else f"${r.cost_per_case:.4f} a case"


def _ineligible_note(rows: Sequence[ExtractionRow], source: str) -> str:
    notes = [f"{label(r.setting)} ({why})" for r in rows if (why := r.incomplete()) is not None]
    return f" Not eligible on {source}: {'; '.join(notes)}." if notes else ""


def _nothing_passes(rows: Sequence[ExtractionRow], source: str) -> str:
    near = _closest(rows)
    return (
        f" The closest on {source} is {label(near.setting)}, which fails on: "
        f"{', '.join(near.problems())}."
    )


def _written_info(written: Sequence[ExtractionRow]) -> str:
    """The written rows' result, as information next to a browser result that cannot pick."""
    if not written:
        return ""
    head = " On written text only (information, not a pick):"
    passing = _cheapest_first(r for r in written if not r.problems())
    if passing:
        best = passing[0]
        return (
            f"{head} {label(best.setting)} is the cheapest setting passing, at {_cost(best)}; it "
            "is the model setting to use with server speech."
            f"{_ineligible_note(written, WRITTEN)}"
        )
    return (
        f"{head} nothing passes.{_nothing_passes(written, WRITTEN)}"
        f"{_ineligible_note(written, WRITTEN)}"
    )


def pick(summary: Summary) -> Pick:
    """The cheapest passing setting on browser rows (see the module docstring), and why."""
    rows = list(summary.extraction.values())
    written = [r for r in rows if r.source == WRITTEN]
    browser = [r for r in rows if r.source == BROWSER]

    if not browser:
        if not written:
            return Pick(None, "No extraction rows: there is nothing to pick from.")
        note = (
            "No recordings: there are no browser rows, so this is evaluated on written text only, "
            "which measures the model but not speech."
        )
        passing = _cheapest_first(r for r in written if not r.problems())
        if passing:
            best = passing[0]
            reason = (
                f"{note} {label(best.setting)} is the cheapest setting passing on written text, "
                f"at {_cost(best)}.{_ineligible_note(written, WRITTEN)}"
            )
            return Pick(best.setting, reason)
        reason = (
            f"{note} Nothing passes on written text.{_nothing_passes(written, WRITTEN)}"
            f"{_ineligible_note(written, WRITTEN)}"
        )
        return Pick(None, reason)

    if summary.uncovered:
        n = len(summary.uncovered)
        head = (
            f"{n} cases have no browser transcript — re-record them, or try server speech"
            if n != 1
            else "1 case has no browser transcript — re-record it, or try server speech"
        )
        reason = (
            f"{head} (cases {', '.join(summary.uncovered)}). A browser pick needs a transcript "
            f"of every case with something to grade.{_written_info(written)}"
        )
        return Pick(None, reason)

    passing = _cheapest_first(r for r in browser if not r.problems())
    if passing:
        best = passing[0]
        reason = (
            f"{label(best.setting)} is the cheapest setting with invented 0, overwritten 0 and "
            f"field accuracy >= 90.0% on browser transcripts, at {_cost(best)}."
            f"{_ineligible_note(browser, BROWSER)}"
        )
        return Pick(best.setting, reason)

    on_written = _cheapest_first(r for r in written if not r.problems())
    if on_written:
        model = on_written[0]
        reason = (
            f"Nothing passes on browser transcripts, but {label(model.setting)} passes on "
            "written text: the speech side is the problem, so try server speech with "
            f"{label(model.setting)} as the model setting (the cheapest passing on written text, "
            f"at {_cost(model)})."
            f"{_nothing_passes(browser, BROWSER)}{_ineligible_note(browser, BROWSER)}"
        )
        return Pick(None, reason)
    reason = (
        "Nothing passes on browser transcripts or on written text."
        f"{_nothing_passes(browser, BROWSER)}{_ineligible_note(browser, BROWSER)}"
        f"{_ineligible_note(written, WRITTEN)}"
    )
    return Pick(None, reason)


# --- report.md ------------------------------------------------------------------------------------

DASH = "—"


def _pct(value: float | None) -> str:
    return DASH if value is None else f"{value * 100:.1f}%"


def _usd(value: Decimal | None) -> str:
    return DASH if value is None else f"{value:.4f}"


def _secs(value: float | None) -> str:
    return DASH if value is None else f"{value:.2f}"


def _money(value: object) -> Decimal:
    """The gateway's float dollars as a Decimal, through their shortest repr."""
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(str(value))


def _table(head: Sequence[str], body: Iterable[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(cells) + " |" for cells in body]
    return lines


# How many identical infra errors in a row stop a run (run.MAX_SAME_ERROR_IN_A_ROW).
SAME_ERROR_IN_A_ROW = 5


def _stopped(stopped: object) -> str:
    reason = stopped.get("reason") if isinstance(stopped, Mapping) else None
    if reason == "budget_exhausted":
        return "the trial budget ran out"
    if reason == "unreachable":
        return "the gateway stopped answering"
    if reason == "repeated_error" and isinstance(stopped, Mapping):
        return (
            f"the gateway answered {_code(stopped.get('code'))} {SAME_ERROR_IN_A_ROW} times in a "
            "row: fix that before re-running"
        )
    return "the budget ran out, the gateway stopped answering, or it kept giving one error"


def _header(results: Mapping[str, Any]) -> list[str]:
    lines = ["# Voice-add trial report", ""]
    if results.get("incomplete"):
        lines += [
            f"> **Incomplete**: the run stopped early ({_stopped(results.get('stopped'))}). A "
            "setting with turns not run is not eligible for the pick: re-run it.",
            "",
        ]
    regraded = results.get("regraded")
    if isinstance(regraded, Mapping):
        changed = [str(c) for c in regraded.get("inputs_changed") or []]
        if changed:
            lines += [
                f"> **Inputs changed** since the run for cases {', '.join(changed)}: their "
                "sentence, start form, history or the vocabulary is not what the model was given. "
                "Their answers are graded against the current cases, but re-run them to measure "
                "the new inputs.",
                "",
            ]
    matrix = ", ".join(
        f"{m.get('name', '?')} = {label((m['model'], m['effort']))}"
        for m in results.get("matrix") or []
    )
    missing = results.get("missing_transcripts") or []
    lines += [
        f"- Run started: {results.get('started_at') or 'unknown'}",
        f"- Prompt: `{results.get('prompt_sha256') or 'unknown'}`",
        f"- Matrix: {matrix or 'none'}",
        f"- Sources: {', '.join(results.get('sources') or []) or 'none'}",
        "- Cases without a browser transcript (written only): "
        + (", ".join(str(c) for c in missing) or "none"),
    ]
    if isinstance(regraded, Mapping):
        lines.append(
            f"- Regraded: {regraded.get('at') or 'unknown'}, with the cases and grader of that "
            "time (no new calls)"
        )
    return [*lines, ""]


METHOD = [
    "## Method",
    "",
    "- `written` sends the case's sentence as written (a clean measure of the model); `browser` "
    "sends the browser's transcript of the owner's recording (what real use looks like). In both, "
    "earlier turns in the history are the cases' written sentences.",
    "- Field and required accuracy count positive expectations only (Σcorrect / Σtotal over the "
    "turns, micro-averaged), so doing nothing earns nothing and a turn with nothing to fill adds "
    "nothing. A field the case expects empty is graded only through **invented**.",
    "- A model failure (the model's answer was unusable) is a failed turn: its items count with "
    "nothing correct, and its reply as not ok. An infra error is left out of accuracy, counted in "
    "its column, and makes the setting ineligible for the pick.",
    "- Cost per case is the mean over successful calls; p50 / p95 latency are nearest-rank over "
    "successful calls.",
    "- Max output tokens is the most one successful call used, thinking included (size "
    "`person_add.max_output_tokens` from it); Truncated counts answers cut off at the output cap "
    "(also model errors).",
    "- A browser pick needs a browser transcript of every case with something to grade. A failing "
    "browser case shows its browser CER: a high one points at speech, not at the model.",
    "",
]


def _extraction(summary: Summary) -> list[str]:
    head = (
        "Model",
        "Effort",
        "Source",
        "Turns",
        "Field acc.",
        "Required acc.",
        "Invented",
        "Overwritten",
        "New skill when existing",
        "Reply ok",
        "Cost / case ($)",
        "p50 (s)",
        "p95 (s)",
        "Max output tokens",
        "Model errors",
        "Truncated",
        "Infra errors",
    )
    body = [
        (
            r.model,
            r.effort or DASH,
            r.source,
            str(r.turns) + (f" ({r.not_run} not run)" if r.not_run else ""),
            _pct(r.field_accuracy),
            _pct(r.required_accuracy),
            str(r.invented),
            str(r.overwritten),
            str(r.new_skill_when_existing),
            _pct(r.reply_ok_rate),
            _usd(r.cost_per_case),
            _secs(r.p50_s),
            _secs(r.p95_s),
            DASH if r.max_output_tokens is None else str(r.max_output_tokens),
            str(r.model_errors),
            str(r.truncated),
            str(r.infra_errors),
        )
        for r in summary.extraction.values()
    ]
    if not body:
        return ["## Extraction", "", "No extraction rows.", ""]
    return ["## Extraction", "", *_table(head, body), ""]


def _failing_line(f: FailingCase) -> str:
    case = f"case {f.case_id}" + ("" if f.cer is None else f" (browser CER {_pct(f.cer)})")
    if f.failure == "model":
        return f"- {case}: model failure ({f.error})"
    if f.failure is not None:
        return f"- {case}: infra error ({f.error})"
    parts = [
        f"{what} {', '.join(names)}"
        for what, names in (
            ("invented", f.invented),
            ("overwritten", f.overwritten),
            ("wrong", f.wrong),
        )
        if names
    ]
    return f"- {case}: {'; '.join(parts)}"


def _failing(summary: Summary) -> list[str]:
    lines = ["## Failing cases", ""]
    rows = [r for r in summary.extraction.values() if r.failing]
    if not rows:
        return [*lines, "None: every turn was right.", ""]
    for r in rows:
        lines += [f"### {label(r.setting)}, {r.source}", ""]
        lines += [_failing_line(f) for f in r.failing]
        lines.append("")
    return lines


def _speech(summary: Summary) -> list[str]:
    lines = ["## Speech", ""]
    if not summary.speech and not summary.browser_cases:
        return [*lines, "No speech rows: the run had no recordings.", ""]
    body = [
        (
            s.provider,
            str(s.calls),
            str(s.errors),
            _pct(s.mean_cer),
            _usd(s.cost_per_minute),
            _secs(s.p50_s),
        )
        for s in summary.speech.values()
    ]
    if summary.browser_cases:
        body.append(
            (
                "browser (Web Speech)",
                str(summary.browser_cases),
                DASH,
                _pct(summary.browser_cer),
                DASH,
                DASH,
            )
        )
    head = ("Provider", "Calls", "Errors", "Mean CER", "Cost / minute ($)", "p50 (s)")
    return [
        *lines,
        "Character error rate against the sentence as written; cost per minute is Σcost / Σseconds "
        "x 60 over successful calls.",
        "",
        *_table(head, body),
        "",
    ]


def _spend(results: Mapping[str, Any]) -> list[str]:
    rows = [*(results.get("extraction") or []), *(results.get("speech") or [])]
    answered = sum((Decimal(str(r.get("cost_usd", "0"))) for r in rows), Decimal(0))
    lines = [
        "## Spend",
        "",
        f"- Per-call cost as answered: ${_usd(answered)}. It understates the spend: a model "
        "failure is billed by the gateway but shows $0 here.",
    ]
    usage = results.get("usage")
    if isinstance(usage, Mapping) and "settled_usd" in usage:
        settled = _money(usage["settled_usd"])
        reserved = _money(usage.get("reserved_usd", 0))
        lines.append(
            f"- The true total, from the gateway's ledger for the trial app in "
            f"{usage.get('period', 'the run month')}: ${_usd(settled + reserved)} "
            f"(${_usd(settled)} settled + ${_usd(reserved)} reserved). It is the whole month, so "
            "it includes any earlier run that month."
        )
    elif isinstance(usage, Mapping) and "error" in usage:
        lines.append(
            f"- No usage total: the gateway's usage call failed ({_code(usage['error'])})."
        )
    else:
        lines.append("- No usage total in results.json.")
    return [*lines, ""]


def _pick(summary: Summary) -> list[str]:
    p = pick(summary)
    choice = DASH if p.choice is None else label(p.choice)
    return ["## Pick", "", f"**Choice:** {choice}", "", p.reason, ""]


def load_results(path: Path) -> dict[str, Any]:
    """A results.json document; ValueError when it is not one, OSError when it cannot be read."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("extraction", []), list):
        raise ValueError("not a results.json document")
    return doc


def write(results: dict[str, Any], out_dir: Path) -> Path:
    """Write `out_dir/report.md` for a results.json document and return its path."""
    summary = summarise(results)
    lines = [
        *_header(results),
        *METHOD,
        *_extraction(summary),
        *_failing(summary),
        *_speech(summary),
        *_spend(results),
        *_pick(summary),
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m scripts.voice_add_trial.report",
        description="Rebuild report.md (next to results.json) from a trial run's results.json.",
    )
    p.add_argument("results", type=Path, help="the run's results.json")
    args = p.parse_args(argv)
    try:
        results = load_results(args.results)
    except (OSError, ValueError) as e:
        print(f"Cannot read {args.results}: {e}", file=sys.stderr)
        return 2
    print(f"Report: {write(results, args.results.parent)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
