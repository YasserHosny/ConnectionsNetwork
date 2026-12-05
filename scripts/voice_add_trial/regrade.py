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

The run's own case ids (`case_ids`) are compared with the cases file's. A case added since the run
is named under `regraded.added`; one with graded items is also `unmeasured`, and the report counts
it as a turn not run for every setting, so nothing is picked until a re-run. A case the run had
that is gone from the cases file is named under `regraded.removed` (or, when it has rows, regrade
refuses: those rows cannot be graded). A grading exception on a row keeps the row and its answer,
with `grade_error` (the class name) and `failure: "model"`, as in run.py.

Exit codes: 0 done, 2 cannot (no such file, not JSON, a case the cases file does not have, a bad
cases file, a run holding the directory: its `.run.lock` is there).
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
from scripts.voice_add_trial.run import (
    LOCK_NAME,
    WRITTEN,
    cases_with_items,
    input_sha256,
    save_results,
)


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


def _run_case_ids(results: Mapping[str, Any]) -> list[str]:
    """The case ids the run was made with: `case_ids`, or (an older run) every id it mentions."""
    if isinstance(results.get("case_ids"), list):
        return [str(c) for c in results["case_ids"]]
    seen = [
        *(str(c) for c in results.get("missing_transcripts") or []),
        *(str(b.get("case_id")) for b in results.get("browser_speech") or []),
        *(str(r.get("case_id")) for r in results.get("extraction") or []),
    ]
    return list(dict.fromkeys(seen))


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
            graded = grade_turn(
                case,
                start,
                draft,
                cases.vocabulary,
                start_declined=declined,
                quotes=row.get("source") == WRITTEN,
            )
        except Exception as e:  # noqa: BLE001 - a grader bug must not lose the stored answers
            # As in run.py: the class name only, and the turn counts as a model failure.
            row.update(grade=None, grade_error=type(e).__name__)
            if answered:
                row["failure"] = "model"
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
    with_items = cases_with_items(cases)
    run_ids = _run_case_ids(results)
    added = [c for c in order if c not in set(run_ids)]
    out["cases_with_items"] = with_items
    out["regraded"] = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "rows": len(rows),
        "kept": kept,
        "inputs_changed": [c for c in order if c in changed],
        # Cases in the cases file that the run never had: the ones with graded items were not
        # measured, so report.py counts them as turns not run for every setting.
        "added": added,
        "unmeasured": [c for c in added if c in with_items],
        # Cases the run had that the cases file no longer has (and that have no rows: a row of
        # a removed case is an error above).
        "removed": [c for c in run_ids if c not in by_id],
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
    lock = args.results.parent / LOCK_NAME
    if lock.exists():
        print(
            f"Cannot regrade {args.results}: a run is using that directory ({lock} is there). "
            "Wait for it to finish; if none is going, see run.py's message on clearing the lock.",
            file=sys.stderr,
        )
        return 2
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
    if info["unmeasured"]:
        print(
            f"Cases {', '.join(info['unmeasured'])} were added since the run and have graded "
            "items: they were never measured, so no setting can be picked until a re-run.",
            file=sys.stderr,
        )
    if info["removed"]:
        print(
            f"Cases {', '.join(info['removed'])} are no longer in the cases file.", file=sys.stderr
        )
    print(f"Regraded {info['rows']} rows. Results: {args.results}; report: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
