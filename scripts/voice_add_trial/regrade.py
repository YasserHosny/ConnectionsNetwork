"""Grade a run's stored answers again, with no gateway calls (spec 9, step 4).

Run from the repo root after changing `cases.yaml` or the grader:

    uv run --project apps/api python -m scripts.voice_add_trial.regrade \\
        scripts/voice_add_trial/out/results.json [--cases PATH]

Every extraction row is graded again from what run.py stored with it: the parsed answer (`draft`)
and the form and declined set the turn started from (`start`, `start_declined`), against the
current expectations and grader. A failed turn (no answer) gets its `fields_total` and
`required_total` again, from an empty draft. Then results.json is rewritten in place and
`report.md` (next to it) rebuilt.

It never sends anything, so it measures the cases, not the models. When a turn's input differs
from what the model was given (its sentence, start form, history or the vocabulary changed, by
`input_sha256`), the answer is still graded, but the case is named under
`regraded.inputs_changed` and in the report: re-run those cases to measure the new inputs.
A row with no stored draft (from an older run) keeps its grade and is counted as `kept`.

Exit codes: 0 done, 2 cannot (no such file, not JSON, a case the cases file does not have, a bad
cases file).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from connections_api.modules.assistant.contract import Draft
from connections_api.modules.assistant.fields import FormState
from connections_api.modules.assistant.prompt import build_context, build_messages

from scripts.voice_add_trial import report
from scripts.voice_add_trial.cases import (
    CASES_PATH,
    CasesError,
    TrialCases,
    TurnCase,
    load_cases,
    start_state,
)
from scripts.voice_add_trial.grade import grade_turn
from scripts.voice_add_trial.run import cases_with_items, input_sha256, save_results


class RegradeError(ValueError):
    """results.json cannot be graded with these cases."""


def _draft(stored: Mapping[str, Any]) -> Draft:
    return Draft(
        changes=dict(stored.get("changes") or {}),
        reply=str(stored.get("reply") or ""),
        declined=list(stored.get("declined") or []),
        new_skills=list(stored.get("new_skills") or []),
        dropped=list(stored.get("dropped") or []),
    )


def _start(
    row: Mapping[str, Any], cases: TrialCases, case: TurnCase
) -> tuple[FormState, list[str]]:
    """The start the model saw (stored with the row), or today's when the row has none."""
    if isinstance(row.get("start"), Mapping) and isinstance(row.get("start_declined"), list):
        return FormState.model_validate(row["start"]), list(row["start_declined"])
    start, declined, _ = start_state(cases, case)
    return start, declined


def _input_changed(row: Mapping[str, Any], cases: TrialCases, case: TurnCase) -> bool:
    stored = row.get("input_sha256")
    if not isinstance(stored, str):
        return False
    start, declined, history = start_state(cases, case)
    context = build_context(cases.vocabulary, start, declined)
    messages = build_messages(history, case.say)
    return input_sha256(context, messages, str(row.get("source"))) != stored


def regrade(results: dict[str, Any], cases: TrialCases) -> dict[str, Any]:
    """`results` graded again with `cases` (a new document; the input is not changed)."""
    by_id = {c.id: c for c in cases.cases}
    out = json.loads(json.dumps(results))
    rows: list[dict[str, Any]] = out.get("extraction") or []
    unknown = sorted({str(r.get("case_id")) for r in rows} - set(by_id))
    if unknown:
        raise RegradeError(f"results.json has cases the cases file does not: {', '.join(unknown)}")

    kept = 0
    changed: set[str] = set()
    for row in rows:
        case = by_id[str(row["case_id"])]
        start, declined = _start(row, cases, case)
        if _input_changed(row, cases, case):
            changed.add(case.id)
        answered = row.get("error") is None
        stored = row.get("draft")
        if answered and not isinstance(stored, Mapping):
            kept += 1
            continue
        draft = _draft(stored) if answered and isinstance(stored, Mapping) else Draft()
        try:
            graded = grade_turn(case, start, draft, cases.vocabulary, start_declined=declined)
        except Exception as e:  # noqa: BLE001 - a grader bug must not lose the stored answers
            # As in run.py: the class name only, and the turn counts as a model failure.
            row.update(grade=None, grade_error=type(e).__name__, failure="model")
            try:
                empty = grade_turn(case, start, Draft(), cases.vocabulary, start_declined=declined)
            except Exception:  # noqa: BLE001
                continue
            row["fields_total"] = empty.fields_total
            row["required_total"] = empty.required_total
            continue
        if row.pop("grade_error", None) is not None and answered:
            row["failure"] = None
        row["grade"] = asdict(graded) if answered else None
        row["fields_total"] = graded.fields_total
        row["required_total"] = graded.required_total

    order = [c.id for c in cases.cases]
    out["cases_with_items"] = cases_with_items(cases)
    out["regraded"] = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "rows": len(rows),
        "kept": kept,
        "inputs_changed": [c for c in order if c in changed],
    }
    return out


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m scripts.voice_add_trial.regrade",
        description="Grade a trial run's stored answers again (no gateway calls) and rebuild "
        "its report.",
    )
    p.add_argument("results", type=Path, help="the run's results.json (rewritten in place)")
    p.add_argument("--cases", type=Path, default=CASES_PATH, help="default: the committed cases")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        results = report.load_results(args.results)
        regraded = regrade(results, load_cases(args.cases))
    except (OSError, ValueError, CasesError) as e:
        print(f"Cannot regrade {args.results}: {e}", file=sys.stderr)
        return 2

    save_results(regraded, args.results)
    path = report.write(regraded, args.results.parent)
    info = regraded["regraded"]
    if info["kept"]:
        print(
            f"{info['kept']} answered rows have no stored draft (an older run): their grades are "
            "unchanged.",
            file=sys.stderr,
        )
    if info["inputs_changed"]:
        print(
            "The model saw other inputs for cases "
            f"{', '.join(info['inputs_changed'])} (their sentence, start form, history or the "
            "vocabulary changed since the run): re-run them to measure the new inputs.",
            file=sys.stderr,
        )
    print(f"Regraded {info['rows']} rows. Results: {args.results}; report: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
