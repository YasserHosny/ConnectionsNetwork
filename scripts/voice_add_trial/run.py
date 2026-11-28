"""The model trial runner (spec 9, steps 2-3), against a LOCAL Assistant Gateway.

Run from the repo root, with the trial app's key in the environment (never as an argument):

    AG_TRIAL_KEY=... uv run --project apps/api python -m scripts.voice_add_trial.run \\
        [--bundle PATH] [--matrix haiku,sonnet-low,sonnet-medium,opus-low] \\
        [--speech openai,...] [--gateway URL] [--out DIR] [--yes]

Without `--yes` it sends nothing: it prints the planned calls and their worst-case cost, then
exits 0. With `--yes`, in order:
1. speech: each bundle recording through each `--speech` provider (CER against the case's `say`);
2. extraction: every matrix setting x case x source. `written` sends the case's `say`; `browser`
   sends the bundle's transcript, when the bundle has one (otherwise the case is listed under
   `missing_transcripts`). Each turn starts from `start_state`; earlier turns in the history are
   the cases' written sentences.
`results.json` is rewritten (atomically) after every call, so a crash loses nothing. When the
budget runs out the run stops, is marked `incomplete`, and still writes its results and report.

Exit codes: 0 done (or planned), 1 stopped by the budget, 2 cannot run (no key, a bad bundle, the
gateway unreachable or refusing the key on the first call).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from connections_api.modules.assistant.contract import parse_draft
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
    GatewayClient,
)
from scripts.voice_add_trial.grade import cer, grade_turn

KEY_ENV = "AG_TRIAL_KEY"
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
# framing, all at the dearest input rate, plus the eval use case's max_output_tokens.
EXTRA_INPUT_TOKENS = 4096
MAX_OUTPUT_TOKENS = 2000
# Speech prices are the owner's to check (spec 3); this matches local.yaml's placeholder.
SPEECH_PLACEHOLDER_PER_MINUTE = Decimal("0.006")
MAX_AUDIO_SECONDS = 60  # the eval use case's max_audio_seconds
_MILLION = Decimal(1_000_000)
_CENT = Decimal("0.01")

# Results from different prompt versions must not be mixed in one report.
PROMPT_SHA256 = hashlib.sha256(
    (SYSTEM_PROMPT + json.dumps(OUTPUT_SCHEMA, sort_keys=True)).encode("utf-8")
).hexdigest()


def call_worst_case(price: Price, input_bytes: int) -> Decimal:
    """The most one call can cost: (bytes + 4096) at the dearest input rate + 2000 output."""
    dearest = max(price.input, price.cache_write, price.cache_read)
    tokens_in = Decimal(input_bytes + EXTRA_INPUT_TOKENS)
    return (tokens_in * dearest + Decimal(MAX_OUTPUT_TOKENS) * price.output) / _MILLION


def round_up_cents(amount: Decimal) -> Decimal:
    return amount.quantize(_CENT, rounding=ROUND_CEILING)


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
        parts = [SYSTEM_PROMPT, self.context, *(m["content"] for m in self.messages)]
        schema = json.dumps(OUTPUT_SCHEMA)
        return sum(len(p.encode("utf-8")) for p in parts) + len(schema.encode("utf-8"))


def _matrix(value: str) -> list[Setting]:
    names = [n.strip() for n in value.split(",") if n.strip()]
    unknown = [n for n in names if n not in MATRIX]
    if unknown or not names:
        raise argparse.ArgumentTypeError(
            f"unknown matrix names {unknown}; choose from {DEFAULT_MATRIX}"
        )
    return [Setting(n, *MATRIX[n]) for n in dict.fromkeys(names)]


def _providers(value: str) -> list[str]:
    names = [n.strip() for n in value.split(",") if n.strip()]
    if any(not re.fullmatch(r"[a-z0-9_-]+", n) for n in names):
        raise argparse.ArgumentTypeError("speech providers are names such as openai,elevenlabs")
    return list(dict.fromkeys(names))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m scripts.voice_add_trial.run",
        description=f"Run the voice-add model trial against a local gateway (key in ${KEY_ENV}).",
    )
    p.add_argument("--bundle", type=Path, help="bundle.json saved by record.html")
    p.add_argument("--matrix", type=_matrix, default=_matrix(DEFAULT_MATRIX), help=DEFAULT_MATRIX)
    p.add_argument("--speech", type=_providers, default=[], help="server speech providers")
    p.add_argument("--gateway", default=DEFAULT_GATEWAY, help=f"default {DEFAULT_GATEWAY}")
    p.add_argument("--out", type=Path, default=OUT_DIR, help="where results.json and report.md go")
    p.add_argument("--yes", action="store_true", help="really make the calls (they cost money)")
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


def _print_plan(jobs: Sequence[Job], audios: int, providers: Sequence[str]) -> None:
    llm = sum((call_worst_case(PRICES[j.setting.model], j.input_bytes()) for j in jobs), Decimal(0))
    speech_calls = audios * len(providers)
    speech = speech_calls * Decimal(MAX_AUDIO_SECONDS) / 60 * SPEECH_PLACEHOLDER_PER_MINUTE
    settings = len({j.setting for j in jobs})
    print(
        f"Planned: {len(jobs)} extraction calls ({settings} settings), "
        f"{speech_calls} speech calls ({audios} recordings x {len(providers)} providers)."
    )
    print(
        f"The worst case is ${round_up_cents(llm + speech)}: extraction ${round_up_cents(llm)}, "
        f"speech ${round_up_cents(speech)} at a placeholder price of "
        f"${SPEECH_PLACEHOLDER_PER_MINUTE} a minute and {MAX_AUDIO_SECONDS} s a recording."
    )
    print("Nothing was sent. Run again with --yes to make these calls.")


# --- the run --------------------------------------------------------------------------------------


def _write(results: Mapping[str, Any], out_dir: Path) -> None:
    """Replace results.json in one step, so a crash leaves the previous complete file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / "results.json.tmp"
    tmp.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, out_dir / "results.json")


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
        _print_plan(jobs, len(audios), args.speech)
        return 0

    key = env.get(KEY_ENV, "")
    if not key:
        print(f"Set {KEY_ENV} to the trial app's key (it is never an argument).", file=sys.stderr)
        return 2

    transcripts = {c.id: item.transcript for c in cases.cases if (item := bundle.get(c.id))}
    results: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "gateway": args.gateway,
        "prompt_sha256": PROMPT_SHA256,
        "matrix": [asdict(s) for s in args.matrix],
        "sources": [WRITTEN, BROWSER] if any(j.source == BROWSER for j in jobs) else [WRITTEN],
        "speech_providers": args.speech,
        "incomplete": False,
        "missing_transcripts": [c.id for c in cases.cases if transcripts.get(c.id) is None],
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
                        }
                    )
                    _write(results, args.out)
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
                grade = None
                if answer.error is None:
                    draft = parse_draft(answer.output, cases.vocabulary)
                    grade = asdict(
                        grade_turn(
                            job.case,
                            job.start,
                            draft,
                            cases.vocabulary,
                            start_declined=job.declined,
                        )
                    )
                results["extraction"].append(
                    {
                        "case_id": job.case.id,
                        "model": job.setting.model,
                        "effort": job.setting.effort,
                        "source": job.source,
                        "grade": grade,
                        "cost_usd": str(answer.cost_usd),
                        "latency_s": answer.latency_s,
                        "error": answer.error,
                    }
                )
                _write(results, args.out)
        except BudgetExhausted:
            results["incomplete"] = True
            print("The trial budget is used up: the run stopped early.", file=sys.stderr)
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
