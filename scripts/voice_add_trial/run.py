"""The model trial runner (spec 9, steps 2-3), against a LOCAL Assistant Gateway.

Run from the repo root, with the trial app's key in the environment (never as an argument):

    AG_TRIAL_KEY=... uv run --project apps/api python -m scripts.voice_add_trial.run \\
        [--bundle PATH] [--matrix haiku,sonnet-low,sonnet-medium,opus-low] \\
        [--speech openai,...] [--speech-price USD_PER_MINUTE] [--gateway URL] [--out DIR] [--yes]

Without `--yes` it sends nothing: it prints the planned calls and their worst-case cost, then
exits 0. With `--yes`, in order:
1. speech: each bundle recording through each `--speech` provider (CER against the case's `say`);
2. extraction: every matrix setting x case x source. `written` sends the case's `say`; `browser`
   sends the bundle's transcript, when the bundle has one (otherwise the case is listed under
   `missing_transcripts`). Each turn starts from `start_state`; earlier turns in the history are
   the cases' written sentences.
Settings run cheapest first. `results.json` is rewritten (atomically, through a temporary file of
its own) after every call, so a crash loses nothing; a `--yes` run refuses to replace an existing
one without `--overwrite`. A `--yes` run owns its `--out` directory: it creates `.run.lock` there
(pid and start time) before anything else, refuses (exit 2) when one is already there, and removes
it when it ends. When
the budget runs out, three calls in a row find the gateway unreachable, or five calls in a row get
the same infra error code (`provider_unavailable` when the gateway has no provider key, say), the
run stops, is marked `incomplete` (with the reason in `stopped`), and still writes its results and
report.

Every extraction row carries its turn's `fields_total` and `required_total` (for an error row,
from grading an empty draft; its `grade` stays null), so the report can count a model failure as
a failed turn. Every error row has `failure`: "model" when the model's answer was unusable (the
gateway's `provider_bad_output` / `provider_truncated` / `provider_refused`, which it bills, so
`billed` is "unknown" and `cost_usd` "0" understates the spend: the final `usage` block is the true
total), else "infra". `truncated` is true when the answer was cut off at the output cap, and
`output_tokens` is what a successful call used (thinking included). A paid answer is never lost to
the grader: when grading raises, the row keeps its `draft`, records `grade_error` (the exception's
class name, never its message) and counts as a model failure.

So that `regrade.py` can grade the same answers again after a change to the cases or the grader,
with no new calls, every row also keeps the parsed answer (`draft`: changes, reply, declined,
new_skills, dropped; null on an error row), the form and declined set the turn started from
(`start`, `start_declined`) and `input_sha256`, a hash of what the model was given. results.json
therefore holds what the models answered: it stays on this machine (`out/` is gitignored), and
report.md never prints it.

Exit codes: 0 done (or planned), 1 stopped early (`incomplete`), 2 cannot run (no key, a bad
bundle, another run holding `--out`, results.json already there, the gateway unreachable or
refusing the key on the first call).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from connections_api.modules.assistant.contract import Draft, parse_draft
from connections_api.modules.assistant.fields import FormState
from connections_api.modules.assistant.prompt import (
    OUTPUT_SCHEMA,
    SYSTEM_PROMPT,
    build_context,
    build_messages,
)

from scripts.voice_add_trial import report
from scripts.voice_add_trial.bundle import BundleAudio, BundleError, BundleItem, load_bundle
from scripts.voice_add_trial.cases import CASES_PATH, TrialCases, TurnCase, load_cases, start_state
from scripts.voice_add_trial.gateway import (
    UNAUTHENTICATED,
    UNREACHABLE,
    BudgetExhausted,
    CallResult,
    GatewayClient,
)
from scripts.voice_add_trial.grade import TurnGrade, cer, grade_turn

KEY_ENV = "AG_TRIAL_KEY"
# Gateway codes for a call the model answered unusably. The gateway settles these with real cost.
TRUNCATED = "provider_truncated"  # cut off at max_output_tokens, thinking included
MODEL_FAILURES = frozenset({"provider_bad_output", TRUNCATED, "provider_refused"})
MAX_UNREACHABLE_IN_A_ROW = 3
MAX_SAME_ERROR_IN_A_ROW = report.SAME_ERROR_IN_A_ROW  # one infra code again and again: fix it
GATEWAY_LOG = "scripts/voice_add_trial/out/gateway.log"
DEFAULT_GATEWAY = "http://127.0.0.1:8100"
OUT_DIR = Path(__file__).with_name("out")
TIMEZONE = ZoneInfo("Africa/Cairo")  # the trial app's timezone: its months are Cairo months

WRITTEN, BROWSER = "written", "browser"

# Matrix name -> (model, effort). Haiku 4.5 has no effort setting, so none is sent for it.
MATRIX: dict[str, tuple[str, str | None]] = {
    "haiku": ("claude-haiku-4-5", None),
    "sonnet-low": ("claude-sonnet-5-5", "low"),
    "sonnet-medium": ("claude-sonnet-5-5", "medium"),
    "opus-low": ("claude-opus-5-5", "low"),
}
DEFAULT_MATRIX = ",".join(MATRIX)


@dataclass(frozen=True)
class Price:
    """USD per million tokens (spec 3; the gateway's local.yaml carries the same numbers)."""

    input: Decimal
    output: Decimal
    cache_write: Decimal
    cache_read: Decimal


PRICES: dict[str, Price] = {
    "claude-haiku-4-5": Price(Decimal("1"), Decimal("5"), Decimal("1.25"), Decimal("0.10")),
    "claude-sonnet-5-5": Price(Decimal("2"), Decimal("10"), Decimal("2.50"), Decimal("0.20")),
    "claude-opus-5-5": Price(Decimal("4"), Decimal("20"), Decimal("5.00"), Decimal("0.20")),
}
assert {model for model, _ in MATRIX.values()} <= set(PRICES), "every matrix model needs a price"

# The worst case of one LLM call: every input byte a token, plus headroom for the request's
# framing, all at the dearest input rate, plus the eval use case's max_output_tokens (local.yaml;
# thinking shares it, so it is twice person_add's until the trial shows what a call uses).
EXTRA_INPUT_TOKENS = 4096
MAX_OUTPUT_TOKENS = 4000
# Speech prices are the owner's to check (spec 3). This default matches local.yaml's placeholder
# and is used for the plan's estimate only (--speech-price); the gateway bills at local.yaml's rate.
SPEECH_PLACEHOLDER_PER_MINUTE = Decimal("0.006")
MAX_AUDIO_SECONDS = 60  # the eval use case's max_audio_seconds
# The expected (not worst) case: a short answer, and the system prompt cached after a setting's
# first call (written to the cache on that call, read from it after).
EXPECTED_OUTPUT_TOKENS = 300
_EFFORT_RANK = {None: 0, "low": 1, "medium": 2}
_MILLION = Decimal(1_000_000)
_CENT = Decimal("0.01")

# Results from different prompt versions must not be mixed in one report.
PROMPT_SHA256 = hashlib.sha256(
    (SYSTEM_PROMPT + json.dumps(OUTPUT_SCHEMA, sort_keys=True)).encode("utf-8")
).hexdigest()


def call_worst_case(price: Price, input_bytes: int) -> Decimal:
    """The most one call can cost: (bytes + 4096) at the dearest input rate + the output cap."""
    dearest = max(price.input, price.cache_write, price.cache_read)
    tokens_in = Decimal(input_bytes + EXTRA_INPUT_TOKENS)
    return (tokens_in * dearest + Decimal(MAX_OUTPUT_TOKENS) * price.output) / _MILLION


def call_expected(price: Price, system_bytes: int, rest_bytes: int, *, first: bool) -> Decimal:
    """A rough cost of one call: the system prompt at the cache rate, the rest at the input rate."""
    cache = price.cache_write if first else price.cache_read
    return (
        Decimal(system_bytes) * cache
        + Decimal(rest_bytes) * price.input
        + Decimal(EXPECTED_OUTPUT_TOKENS) * price.output
    ) / _MILLION


def round_up_cents(amount: Decimal) -> Decimal:
    return amount.quantize(_CENT, rounding=ROUND_CEILING)


def input_sha256(context: str, messages: Sequence[Mapping[str, str]], source: str) -> str:
    """A hash of what the model was given for a turn (the system prompt is `prompt_sha256`).

    A browser transcript is left out (only the bundle has it), so regrade.py can rebuild the hash
    from the cases alone.
    """
    utterance = messages[-1]["content"] if source == WRITTEN else None
    doc = {"context": context, "history": list(messages[:-1]), "utterance": utterance}
    return hashlib.sha256(
        json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def cases_with_items(cases: TrialCases) -> list[str]:
    """The cases with at least one graded item: the ones a browser pick needs transcripts of."""
    out = []
    for case in cases.cases:
        start, declined, _ = start_state(cases, case)
        empty = grade_turn(case, start, Draft(), cases.vocabulary, start_declined=declined)
        if empty.fields_total:
            out.append(case.id)
    return out


# --- the plan -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Setting:
    name: str
    model: str
    effort: str | None


@dataclass(frozen=True)
class Job:
    """One extraction call: a setting, a case and a source, with what it sends."""

    setting: Setting
    case: TurnCase
    source: str
    start: FormState
    declined: list[str]
    context: str
    messages: list[dict[str, str]]

    def input_bytes(self) -> int:
        return len(SYSTEM_PROMPT.encode("utf-8")) + self.uncached_bytes()

    def uncached_bytes(self) -> int:
        """Everything sent but the (cached) system prompt."""
        parts = [self.context, *(m["content"] for m in self.messages), json.dumps(OUTPUT_SCHEMA)]
        return sum(len(p.encode("utf-8")) for p in parts)

    def input_sha256(self) -> str:
        return input_sha256(self.context, self.messages, self.source)


def _matrix(value: str) -> list[Setting]:
    names = [n.strip() for n in value.split(",") if n.strip()]
    unknown = [n for n in names if n not in MATRIX]
    if unknown or not names:
        raise argparse.ArgumentTypeError(
            f"unknown matrix names {unknown}; choose from {DEFAULT_MATRIX}"
        )
    settings = [Setting(n, *MATRIX[n]) for n in dict.fromkeys(names)]
    # Cheapest first, so a run stopped by the cap has the cheap settings whole.
    return sorted(settings, key=lambda s: (PRICES[s.model].output, _EFFORT_RANK[s.effort]))


def _providers(value: str) -> list[str]:
    names = [n.strip() for n in value.split(",") if n.strip()]
    if any(not re.fullmatch(r"[a-z0-9_-]+", n) for n in names):
        raise argparse.ArgumentTypeError("speech providers are names such as openai,elevenlabs")
    return list(dict.fromkeys(names))


def _speech_price(value: str) -> Decimal:
    try:
        price = Decimal(value)
    except ArithmeticError:
        price = Decimal(-1)
    if not price.is_finite() or price < 0:
        raise argparse.ArgumentTypeError("a speech price is USD per minute, such as 0.006")
    return price


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m scripts.voice_add_trial.run",
        description=f"Run the voice-add model trial against a local gateway (key in ${KEY_ENV}).",
    )
    p.add_argument("--bundle", type=Path, help="bundle.json saved by record.html")
    p.add_argument("--matrix", type=_matrix, default=_matrix(DEFAULT_MATRIX), help=DEFAULT_MATRIX)
    p.add_argument("--speech", type=_providers, default=[], help="server speech providers")
    p.add_argument(
        "--speech-price",
        type=_speech_price,
        default=None,
        metavar="USD_PER_MINUTE",
        help=f"speech price for the plan's estimate only (default: a placeholder "
        f"{SPEECH_PLACEHOLDER_PER_MINUTE}); the gateway bills at pricing.speech in its config, so "
        "set both to the same value",
    )
    p.add_argument("--gateway", default=DEFAULT_GATEWAY, help=f"default {DEFAULT_GATEWAY}")
    p.add_argument("--out", type=Path, default=OUT_DIR, help="where results.json and report.md go")
    p.add_argument("--yes", action="store_true", help="really make the calls (they cost money)")
    p.add_argument("--overwrite", action="store_true", help="replace an existing results.json")
    return p


def _plan(
    cases: TrialCases, bundle: Mapping[str, BundleItem], matrix: Sequence[Setting]
) -> list[Job]:
    """Every setting x case x source, setting by setting, so a stopped run has whole settings."""
    per_case = []
    for case in cases.cases:
        start, declined, history = start_state(cases, case)
        context = build_context(cases.vocabulary, start, declined)
        item = bundle.get(case.id)
        texts = [(WRITTEN, case.say)]
        if item is not None and item.transcript is not None:
            texts.append((BROWSER, item.transcript))
        for source, text in texts:
            per_case.append((case, source, start, declined, context, build_messages(history, text)))
    return [
        Job(setting, case, source, start, declined, context, messages)
        for setting in matrix
        for case, source, start, declined, context, messages in per_case
    ]


def _print_plan(
    jobs: Sequence[Job], audios: int, providers: Sequence[str], speech_price: Decimal | None
) -> None:
    llm = sum((call_worst_case(PRICES[j.setting.model], j.input_bytes()) for j in jobs), Decimal(0))
    speech_calls = audios * len(providers)
    per_minute = SPEECH_PLACEHOLDER_PER_MINUTE if speech_price is None else speech_price
    priced = (
        f"a placeholder price of ${per_minute} a minute"
        if speech_price is None
        else f"${per_minute} a minute (--speech-price)"
    )
    speech = speech_calls * Decimal(MAX_AUDIO_SECONDS) / 60 * per_minute
    settings = len({j.setting for j in jobs})
    system_bytes = len(SYSTEM_PROMPT.encode("utf-8"))
    seen: set[Setting] = set()
    expected = Decimal(0)
    for j in jobs:
        price = PRICES[j.setting.model]
        expected += call_expected(
            price, system_bytes, j.uncached_bytes(), first=j.setting not in seen
        )
        seen.add(j.setting)
    print(
        f"Planned: {len(jobs)} extraction calls ({settings} settings), "
        f"{speech_calls} speech calls ({audios} recordings x {len(providers)} providers)."
    )
    print(
        f"The worst case is ${round_up_cents(llm + speech)}: extraction ${round_up_cents(llm)}, "
        f"speech ${round_up_cents(speech)} at {priced} and {MAX_AUDIO_SECONDS} s a recording."
    )
    print(
        f"Expected (a rough estimate, not a limit): about ${round_up_cents(expected + speech)}, "
        f"with the system prompt cached after each setting's first call, "
        f"{EXPECTED_OUTPUT_TOKENS} output tokens a call and speech at the worst case."
    )
    print(
        "The gateway enforces the trial cap on every call: a run that reaches it stops "
        "incomplete, with whole settings, cheapest first."
    )
    print("Nothing was sent. Run again with --yes to make these calls.")


# --- the run --------------------------------------------------------------------------------------


def save_results(results: Mapping[str, Any], path: Path) -> None:
    """Replace `path` in one step, so a crash leaves the previous complete file.

    Each write goes through its own temporary file next to `path`, so two writers never share one.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False
    ) as f:
        tmp = Path(f.name)
    try:
        tmp.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


LOCK_NAME = ".run.lock"


def _lock(out_dir: Path) -> Path | None:
    """Take `out_dir` for this run (`.run.lock`, created only if absent), or None: it is taken.

    The lock records this process's pid and start time; main removes it when the run ends.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / LOCK_NAME
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        print(
            f"Another run is using {out_dir} ({path} is there). Wait for it to finish, or use "
            f"another --out. If no run is going (it crashed or was killed), check that the pid "
            f"in {path} is gone, then clear it: rm {path}",
            file=sys.stderr,
        )
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        started = datetime.now(UTC).isoformat(timespec="seconds")
        json.dump({"pid": os.getpid(), "started_at": started}, f)
    return path


def _write(results: Mapping[str, Any], out_dir: Path) -> None:
    save_results(results, out_dir / "results.json")


class _GatewayGone(Exception):
    """Several calls in a row found the gateway unreachable."""


class _SameError(Exception):
    """Several calls in a row got the same infra error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _same_error_hint(code: str) -> str:
    if code == "provider_unavailable":
        return (
            "the gateway cannot reach the provider: check that it was started with "
            f"ANTHROPIC_API_KEY (OPENAI_API_KEY for --speech openai), and read {GATEWAY_LOG}"
        )
    return f"read {GATEWAY_LOG}"


def _failure(error: str | None) -> dict[str, str | None]:
    """How a row failed: the model (billed, amount unknown) or the infrastructure."""
    if error is None:
        return {"failure": None}
    if error in MODEL_FAILURES:
        return {"failure": "model", "billed": "unknown"}
    return {"failure": "infra"}


def _first_call_failed(gateway: str, error: str | None) -> bool:
    if error == UNREACHABLE:
        print(
            f"The gateway at {gateway} is not reachable. Start it and run again.", file=sys.stderr
        )
        return True
    if error == UNAUTHENTICATED:
        print(f"The gateway at {gateway} refused the key in ${KEY_ENV}.", file=sys.stderr)
        return True
    return False


def _grade(job: Job, draft: Draft, cases: TrialCases) -> TurnGrade:
    return grade_turn(
        job.case,
        job.start,
        draft,
        cases.vocabulary,
        start_declined=job.declined,
        quotes=job.source == WRITTEN,
    )


def _extraction_row(job: Job, answer: CallResult, cases: TrialCases) -> dict[str, Any]:
    """One extraction row. The paid answer (`draft`) goes in before grading, and a grading
    exception never loses it: the row records `grade_error` (the exception's class name, never
    its message) and counts as a model failure, a failed turn."""
    ok = answer.error is None
    draft = parse_draft(answer.output, cases.vocabulary) if ok else Draft()
    row: dict[str, Any] = {
        "case_id": job.case.id,
        "model": job.setting.model,
        "effort": job.setting.effort,
        "source": job.source,
        "grade": None,
        "fields_total": 0,
        "required_total": 0,
        "cost_usd": str(answer.cost_usd),
        "latency_s": answer.latency_s,
        "output_tokens": answer.output_tokens if ok else None,
        "truncated": answer.error == TRUNCATED,
        "error": answer.error,
        **_failure(answer.error),
        # For regrade.py; report.md never prints these.
        "draft": asdict(draft) if ok else None,
        "start": job.start.model_dump(mode="json"),
        "start_declined": list(job.declined),
        "input_sha256": job.input_sha256(),
    }
    try:
        graded = _grade(job, draft, cases)
    except Exception as e:  # noqa: BLE001 - any grader bug; the paid answer must survive it
        row["grade_error"] = type(e).__name__
        if ok:  # a paid answer that could not be graded; an error row keeps its own failure
            row["failure"] = "model"
        try:
            # What the turn was worth, from an empty draft, so the failed turn counts in full.
            graded = _grade(job, Draft(), cases)
        except Exception:  # noqa: BLE001
            return row
        row.update(fields_total=graded.fields_total, required_total=graded.required_total)
        return row
    # A failed call is graded as an empty draft, for the turn's totals only: the report counts a
    # model failure as a failed turn, so it needs what the turn was worth.
    row.update(
        grade=asdict(graded) if ok else None,
        fields_total=graded.fields_total,
        required_total=graded.required_total,
    )
    return row


def main(
    argv: Sequence[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    environ: Mapping[str, str] | None = None,
    cases_path: Path = CASES_PATH,
) -> int:
    args = _parser().parse_args(argv)
    env = os.environ if environ is None else environ
    cases = load_cases(cases_path)
    bundle: dict[str, BundleItem] = {}
    if args.bundle is not None:
        try:
            bundle = load_bundle(args.bundle, {c.id for c in cases.cases})
        except BundleError as e:
            print(f"Bad bundle: {e}", file=sys.stderr)
            return 2

    jobs = _plan(cases, bundle, args.matrix)
    audios: list[tuple[TurnCase, BundleAudio]] = [
        (c, item.audio)
        for c in cases.cases
        if (item := bundle.get(c.id)) is not None and item.audio is not None
    ]
    if not args.yes:
        _print_plan(jobs, len(audios), args.speech, args.speech_price)
        return 0

    lock = _lock(args.out)
    if lock is None:
        return 2
    try:
        return _run(args, env, cases, bundle, jobs, audios, transport, clock, sleep)
    finally:
        lock.unlink(missing_ok=True)


def _run(
    args: argparse.Namespace,
    env: Mapping[str, str],
    cases: TrialCases,
    bundle: Mapping[str, BundleItem],
    jobs: Sequence[Job],
    audios: Sequence[tuple[TurnCase, BundleAudio]],
    transport: httpx.BaseTransport | None,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> int:
    """A `--yes` run, with the output directory's lock held (main)."""
    if (args.out / "results.json").exists() and not args.overwrite:
        print(
            f"{args.out / 'results.json'} is already there. Move it away, or pass --overwrite.",
            file=sys.stderr,
        )
        return 2
    key = env.get(KEY_ENV, "")
    if not key:
        print(f"Set {KEY_ENV} to the trial app's key (it is never an argument).", file=sys.stderr)
        return 2

    transcripts = {c.id: item.transcript for c in cases.cases if (item := bundle.get(c.id))}
    planned_sources = [WRITTEN, BROWSER] if any(j.source == BROWSER for j in jobs) else [WRITTEN]
    results: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "gateway": args.gateway,
        "prompt_sha256": PROMPT_SHA256,
        "matrix": [asdict(s) for s in args.matrix],
        "sources": planned_sources,
        # What the run set out to do, so a run stopped before its first browser turn is not read
        # as a run with no recordings (report.py), and regrade.py can tell cases added since.
        "planned_sources": planned_sources,
        "planned_browser_cases": list(
            dict.fromkeys(j.case.id for j in jobs if j.source == BROWSER)
        ),
        "case_ids": [c.id for c in cases.cases],
        "speech_providers": args.speech,
        "incomplete": False,
        "stopped": None,
        "missing_transcripts": [c.id for c in cases.cases if transcripts.get(c.id) is None],
        "cases_with_items": cases_with_items(cases),
        "extraction": [],
        "speech": [],
        "browser_speech": [
            {"case_id": c.id, "cer": cer(c.say, text)}
            for c in cases.cases
            if (text := transcripts.get(c.id)) is not None
        ],
        "usage": None,
    }

    client = GatewayClient(args.gateway, key, transport, clock=clock, sleep=sleep)
    first = True
    streak: tuple[str | None, int] = (None, 0)  # the last infra error code, and how often in a row

    def count(error: str | None) -> None:
        nonlocal streak
        if error is None or error in MODEL_FAILURES:
            streak = (None, 0)
            return
        streak = (error, streak[1] + 1 if streak[0] == error else 1)
        if error == UNREACHABLE and streak[1] >= MAX_UNREACHABLE_IN_A_ROW:
            raise _GatewayGone
        if streak[1] >= MAX_SAME_ERROR_IN_A_ROW:
            raise _SameError(error)

    try:
        try:
            for case, audio in audios:
                for provider in args.speech:
                    heard = client.transcribe(audio=audio.data, mime=audio.mime, provider=provider)
                    if first and _first_call_failed(args.gateway, heard.error):
                        return 2
                    first = False
                    results["speech"].append(
                        {
                            "case_id": case.id,
                            "provider": provider,
                            "cer": None if heard.error else cer(case.say, heard.text),
                            "seconds": heard.seconds,
                            "cost_usd": str(heard.cost_usd),
                            "latency_s": heard.latency_s,
                            "error": heard.error,
                            **_failure(heard.error),
                        }
                    )
                    _write(results, args.out)
                    count(heard.error)
            for job in jobs:
                answer = client.complete(
                    model=job.setting.model,
                    effort=job.setting.effort,
                    system=SYSTEM_PROMPT,
                    context=job.context,
                    messages=job.messages,
                    schema=OUTPUT_SCHEMA,
                )
                if first and _first_call_failed(args.gateway, answer.error):
                    return 2
                first = False
                results["extraction"].append(_extraction_row(job, answer, cases))
                _write(results, args.out)
                count(answer.error)
        except BudgetExhausted:
            results["incomplete"] = True
            results["stopped"] = {"reason": "budget_exhausted"}
            print("The trial budget is used up: the run stopped early.", file=sys.stderr)
        except _GatewayGone:
            results["incomplete"] = True
            results["stopped"] = {"reason": UNREACHABLE}
            print(
                f"The gateway at {args.gateway} stopped answering: the run stopped early.",
                file=sys.stderr,
            )
        except _SameError as same:
            results["incomplete"] = True
            results["stopped"] = {"reason": "repeated_error", "code": same.code}
            print(
                f"The gateway answered {same.code} {MAX_SAME_ERROR_IN_A_ROW} times in a row: the "
                f"run stopped early. Fix it before re-running: {_same_error_hint(same.code)}.",
                file=sys.stderr,
            )
        results["usage"] = client.usage(datetime.now(TIMEZONE).strftime("%Y-%m"))
    finally:
        client.close()

    _write(results, args.out)
    path = report.write(results, args.out)
    spent = sum(
        (Decimal(r["cost_usd"]) for r in (*results["extraction"], *results["speech"])), Decimal(0)
    )
    print(
        f"{len(results['extraction'])} extraction and {len(results['speech'])} speech calls, "
        f"${spent} as answered. Results: {args.out / 'results.json'}; report: {path}"
    )
    return 1 if results["incomplete"] else 0


if __name__ == "__main__":
    sys.exit(main())
