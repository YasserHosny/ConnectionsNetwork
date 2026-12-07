"""The gateway client and the trial runner, against a fake gateway (httpx.MockTransport).

No test opens a socket: every request goes to `FakeGateway.handler`, and time is a `FakeClock`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import socket
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from connections_api.modules.assistant.card_prompt import CARD_SYSTEM_PROMPT
from connections_api.modules.assistant.contract import Draft
from connections_api.modules.assistant.fields import FormState
from connections_api.modules.assistant.prompt import OUTPUT_SCHEMA, SYSTEM_PROMPT, Vocabulary

from scripts.voice_add_trial import run as run_module
from scripts.voice_add_trial.cases import CASES_PATH, TurnCase, load_cases, start_state
from scripts.voice_add_trial.gateway import BudgetExhausted, CallResult, GatewayClient
from scripts.voice_add_trial.grade import TurnGrade, cer
from scripts.voice_add_trial.report import summarise
from scripts.voice_add_trial.run import (
    DEFAULT_MATRIX,
    MAX_OUTPUT_TOKENS,
    PRICES,
    call_expected,
    call_worst_case,
    main,
    round_up_cents,
)

TRIAL_KEY = "trial-key-not-real"
GATEWAY = "http://127.0.0.1:8100"
GOOD_OUTPUT = {"changes": {}, "reply": "تمام.", "declined": []}
SPEECH_TEXT = "ضيف كريم سمير"
AUDIO = b"fake webm bytes"
CASES = load_cases(CASES_PATH)
SAY = {c.id: c.say for c in CASES.cases}
BUDGET = {"used_usd": 0.1, "cap_usd": 5.0, "warning": False}


def envelope(status: int, code: str) -> httpx.Response:
    body = {"code": code, "message": "x", "details": None, "trace_id": "t"}
    return httpx.Response(status, json=body)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeGateway:
    """Canned answers per endpoint; records every request and every LLM request body."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.llm_bodies: list[dict[str, Any]] = []
        self.speech_requests: list[httpx.Request] = []
        self.budget_after: int | None = None  # LLM calls answered before budget_exhausted
        self.rate_limited = 0  # 429 rate_limited answers to give before the next real one
        self.llm_error: tuple[int, str] | None = None
        self.crash_after: int | None = None  # LLM calls answered before the handler raises
        self.unreachable = False
        self.unreachable_after: int | None = None  # requests answered before it goes away
        self.output: object = GOOD_OUTPUT  # what every successful LLM call answers
        self.output_tokens = 5

    def handler(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        if self.unreachable_after is not None and len(self.requests) > self.unreachable_after:
            self.unreachable = True
        if self.unreachable:
            raise httpx.ConnectError("connection refused", request=request)
        if self.rate_limited:
            self.rate_limited -= 1
            return envelope(429, "rate_limited")
        path = request.url.path
        if path == "/v1/llm/messages":
            return self._llm(json.loads(request.content))
        if path == "/v1/speech/transcribe":
            self.speech_requests.append(request)
            provider = re.search(rb'name="provider"\r\n\r\n(\w+)', request.content)
            assert provider is not None
            return httpx.Response(
                200,
                json={
                    "text": SPEECH_TEXT,
                    "duration_seconds": 3.5,
                    "provider": provider.group(1).decode(),
                    "cost_usd": 0.00035,
                    "budget": BUDGET,
                },
            )
        if path == "/v1/usage":
            return httpx.Response(
                200, json={"period": request.url.params["period"], "settled_usd": 0.42}
            )
        return envelope(404, "not_found")

    def _llm(self, body: dict[str, Any]) -> httpx.Response:
        if self.crash_after is not None and len(self.llm_bodies) >= self.crash_after:
            raise RuntimeError("the fake gateway crashed")
        if self.budget_after is not None and len(self.llm_bodies) >= self.budget_after:
            return envelope(429, "budget_exhausted")
        self.llm_bodies.append(body)
        if self.llm_error is not None:
            return envelope(*self.llm_error)
        return httpx.Response(
            200,
            json={
                "output": self.output,
                "model": body["model"],
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": self.output_tokens,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
                "cost_usd": 0.001,
                "budget": BUDGET,
            },
        )

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


@pytest.fixture(autouse=True)
def no_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that tries to reach a real host."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a test tried to open a real socket")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def fake() -> FakeGateway:
    return FakeGateway()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def make_bundle(
    tmp_path: Path,
    *,
    without_transcript_for: tuple[str, ...] = (),
    audio_for: tuple[str, ...] = (),
) -> Path:
    """A bundle with a transcript (the case's `say` plus a typo) for every case but the given."""
    items = []
    for c in CASES.cases:
        audio = None
        if c.id in audio_for:
            audio = {"mime": "audio/webm", "data_b64": base64.b64encode(AUDIO).decode()}
        transcript = None if c.id in without_transcript_for else c.say + " يعني"
        items.append({"id": c.id, "transcript": transcript, "audio": audio})
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps({"version": 1, "cases": items}), encoding="utf-8")
    return path


Runner = Callable[..., tuple[int, dict[str, Any] | None]]


@pytest.fixture
def run(fake: FakeGateway, clock: FakeClock, tmp_path: Path) -> Runner:
    """Run the CLI against the fake; return the exit code and results.json (None if absent)."""

    def go(
        *args: str, environ: dict[str, str] | None = None, cases_path: Path = CASES_PATH
    ) -> tuple[int, dict[str, Any] | None]:
        argv = ["--out", str(tmp_path), "--matrix", "haiku", *args]
        code = main(
            argv,
            transport=fake.transport,
            clock=clock,
            sleep=clock.sleep,
            environ={"AG_TRIAL_KEY": TRIAL_KEY} if environ is None else environ,
            cases_path=cases_path,
        )
        results = tmp_path / "results.json"
        return code, json.loads(results.read_text(encoding="utf-8")) if results.exists() else None

    return go


# --- planning without --yes -----------------------------------------------------------------------


def test_without_yes_prints_plan_and_makes_no_calls(
    capsys: pytest.CaptureFixture[str], fake: FakeGateway, run: Runner, tmp_path: Path
) -> None:
    bundle = make_bundle(tmp_path, without_transcript_for=("7",), audio_for=("1", "2"))
    code, results = run(
        "--bundle", str(bundle), "--matrix", "haiku,sonnet-low", "--speech", "openai"
    )
    out = capsys.readouterr().out
    assert code == 0 and results is None
    assert fake.requests == [] and "worst case" in out
    assert "90 extraction calls" in out  # 2 settings x (23 written + 22 browser)
    assert "2 speech calls" in out and "placeholder price" in out


def test_the_plan_needs_no_key(capsys: pytest.CaptureFixture[str], run: Runner) -> None:
    code, _ = run(environ={})
    assert code == 0 and "worst case" in capsys.readouterr().out


def money(text: str, label: str) -> Decimal:
    found = re.search(label + r"[^$]*\$(\d+\.\d\d)", text)
    assert found is not None, label
    return Decimal(found.group(1))


def test_the_plan_gives_an_expected_cost_below_the_worst_case_and_the_cap_rule(
    capsys: pytest.CaptureFixture[str], run: Runner, tmp_path: Path
) -> None:
    run("--bundle", str(make_bundle(tmp_path)), "--matrix", DEFAULT_MATRIX)
    out = capsys.readouterr().out
    worst, expected = money(out, "worst case"), money(out, "Expected")
    assert "rough estimate" in out
    assert Decimal(0) < expected < worst
    assert "enforces the trial cap on every call" in out and "cheapest first" in out


def test_expected_per_call() -> None:
    haiku = PRICES["claude-haiku-4-5"]
    # 1000 system bytes at $1.25/M (first) or $0.10/M (later) + 2000 at $1/M + 300 x $5/M
    assert call_expected(haiku, 1000, 2000, first=True) == Decimal("0.00475")
    assert call_expected(haiku, 1000, 2000, first=False) == Decimal("0.0036")


def test_settings_run_cheapest_first(run: Runner, fake: FakeGateway) -> None:
    _, r = run("--yes", "--matrix", "opus-low,sonnet-medium,haiku,sonnet-low")
    assert r is not None
    assert [m["name"] for m in r["matrix"]] == ["haiku", "sonnet-low", "sonnet-medium", "opus-low"]
    assert fake.llm_bodies[0]["model"] == "claude-haiku-4-5"
    assert fake.llm_bodies[-1]["model"] == "claude-opus-5-5"


def test_worst_case_per_call() -> None:
    # (904 + 4096) tokens x the cache-write price $1.25/M + 4000 x $5/M
    assert call_worst_case(PRICES["claude-haiku-4-5"], 904) == Decimal("0.02625")
    assert round_up_cents(Decimal("0.0101")) == Decimal("0.02")
    assert round_up_cents(Decimal("0.02")) == Decimal("0.02")


def test_the_output_cap_matches_the_eval_use_case_and_leaves_room_for_thinking() -> None:
    config = Path(__file__).parents[3] / "apps/assistant-gateway/config/local.yaml"
    doc = yaml.safe_load(config.read_text(encoding="utf-8"))
    eval_case = doc["apps"]["connections-trial"]["use_cases"]["eval"]
    assert eval_case["max_output_tokens"] == MAX_OUTPUT_TOKENS == 4000


def test_the_matrix_names(run: Runner, fake: FakeGateway) -> None:
    run("--yes", "--matrix", "haiku,sonnet-low,sonnet-medium,opus-low")
    settings = {(b["model"], b.get("effort")) for b in fake.llm_bodies}
    assert settings == {
        ("claude-haiku-4-5", None),
        ("claude-sonnet-5-5", "low"),
        ("claude-sonnet-5-5", "medium"),
        ("claude-opus-5-5", "low"),
    }
    assert all("effort" not in b for b in fake.llm_bodies if b["model"] == "claude-haiku-4-5")


def test_an_unknown_matrix_name_is_an_argument_error(run: Runner) -> None:
    with pytest.raises(SystemExit) as exited:
        run("--matrix", "haiku,gpt-5")
    assert exited.value.code == 2


def test_a_missing_key_exits_2(capsys: pytest.CaptureFixture[str], run: Runner) -> None:
    code, results = run("--yes", environ={})
    assert code == 2 and results is None and "AG_TRIAL_KEY" in capsys.readouterr().err


# --- a run ----------------------------------------------------------------------------------------


def test_run_sends_the_shared_prompt_contract(run: Runner, fake: FakeGateway) -> None:
    run("--yes")
    body = fake.llm_bodies[0]
    assert body["system"] == SYSTEM_PROMPT and body["output_schema"] == OUTPUT_SCHEMA
    assert body["use_case"] == "eval" and body["end_user_id"] == "trial"
    assert body["model"] == "claude-haiku-4-5"
    assert all(r.headers["Authorization"] == f"Bearer {TRIAL_KEY}" for r in fake.requests)


def test_each_source_sends_its_own_text(run: Runner, fake: FakeGateway, tmp_path: Path) -> None:
    _, results = run("--yes", "--bundle", str(make_bundle(tmp_path)))
    assert results is not None
    sent = [b["messages"][-1]["content"] for b in fake.llm_bodies]
    rows = results["extraction"]
    assert len(rows) == len(sent) == 2 * len(CASES.cases)
    for row, text in zip(rows, sent, strict=True):
        expected = SAY[row["case_id"]] + (" يعني" if row["source"] == "browser" else "")
        assert text == expected


def test_missing_transcript_grades_written_only(run: Runner, tmp_path: Path) -> None:
    bundle = make_bundle(tmp_path, without_transcript_for=("7",))
    _, r = run("--yes", "--bundle", str(bundle))
    assert r is not None and "7" in r["missing_transcripts"]
    assert {e["source"] for e in r["extraction"] if e["case_id"] == "7"} == {"written"}
    assert {e["source"] for e in r["extraction"] if e["case_id"] == "8"} == {"written", "browser"}


def test_without_a_bundle_only_written_runs(run: Runner) -> None:
    _, r = run("--yes")
    assert r is not None and r["sources"] == ["written"]
    assert len(r["extraction"]) == len(CASES.cases)
    assert sorted(r["missing_transcripts"]) == sorted(SAY)


def test_budget_exhausted_stops_and_writes_incomplete_report(
    run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    fake.budget_after = 3
    code, r = run("--yes")
    assert r is not None and r["incomplete"] and len(r["extraction"]) == 3
    assert (tmp_path / "report.md").exists()
    assert code == 1


def test_a_complete_run_is_not_incomplete_and_has_a_report(run: Runner, tmp_path: Path) -> None:
    code, r = run("--yes")
    assert code == 0 and r is not None and r["incomplete"] is False
    assert (tmp_path / "report.md").exists()


def test_rows_hold_the_grade_as_a_dict_and_costs_as_strings(run: Runner) -> None:
    _, r = run("--yes")
    assert r is not None
    row = r["extraction"][0]
    assert row["model"] == "claude-haiku-4-5" and row["effort"] is None
    assert row["cost_usd"] == "0.001" and row["error"] is None
    assert row["grade"]["case_id"] == row["case_id"]
    assert {"fields_total", "invented", "overwritten", "reply_ok"} <= set(row["grade"])


@pytest.mark.parametrize(
    ("status", "code", "tags"),
    [
        (502, "provider_bad_output", {"failure": "model", "billed": "unknown"}),
        (502, "provider_truncated", {"failure": "model", "billed": "unknown"}),
        (502, "provider_refused", {"failure": "model", "billed": "unknown"}),
        (502, "provider_unavailable", {"failure": "infra"}),
        (422, "model_not_allowed", {"failure": "infra"}),
    ],
)
def test_error_rows_say_whether_the_model_or_the_infrastructure_failed(
    run: Runner, fake: FakeGateway, status: int, code: str, tags: dict[str, str]
) -> None:
    fake.llm_error = (status, code)
    _, r = run("--yes")
    assert r is not None
    for row in r["extraction"]:
        assert {k: row[k] for k in ("failure", "billed") if k in row} == tags
        assert row["cost_usd"] == "0" and row["grade"] is None


def test_rows_hold_the_parsed_draft_for_regrading(run: Runner, fake: FakeGateway) -> None:
    fake.output = {
        "changes": {"nameAr": "كريم", "skills": [{"label": "باك إند", "category": "technical"}]}
        | {"bogus": 1},
        "reply": "  تمام.  ",
        "declined": ["profession"],
    }
    _, r = run("--yes")
    assert r is not None
    draft = r["extraction"][0]["draft"]
    assert draft == {
        "changes": {
            "nameAr": "كريم",
            "skills": [{"label": "باك إند", "category": "technical", "level": None}],
        },
        "reply": "تمام.",
        "declined": ["profession"],
        "new_skills": ["باك إند"],
        "dropped": ["bogus"],
    }


def test_error_rows_hold_no_draft(run: Runner, fake: FakeGateway) -> None:
    fake.llm_error = (502, "provider_bad_output")
    _, r = run("--yes")
    assert r is not None and all(row["draft"] is None for row in r["extraction"])


def test_rows_hold_the_start_the_turn_was_graded_from(run: Runner) -> None:
    _, r = run("--yes")
    assert r is not None
    by_case = {c.id: c for c in CASES.cases}
    for row in r["extraction"]:
        start, declined, _ = start_state(CASES, by_case[row["case_id"]])
        assert row["start"] == start.model_dump(mode="json")
        assert row["start_declined"] == declined
        assert re.fullmatch(r"[0-9a-f]{64}", row["input_sha256"])
    two = [row for row in r["extraction"] if row["case_id"] == "2"][0]
    assert two["start"]["nameAr"] == "أحمد سمير"  # case 2 starts from case 1's end state


def test_rows_record_output_tokens_and_truncation(run: Runner, fake: FakeGateway) -> None:
    fake.output_tokens = 1234
    _, r = run("--yes")
    assert r is not None
    rows = r["extraction"]
    assert all(row["output_tokens"] == 1234 and row["truncated"] is False for row in rows)
    fake.llm_error = (502, "provider_truncated")
    _, r = run("--yes", "--overwrite")
    assert r is not None
    for row in r["extraction"]:
        assert row["truncated"] is True and row["output_tokens"] is None
        assert row["failure"] == "model"


def test_results_name_the_cases_with_graded_items(run: Runner) -> None:
    _, r = run("--yes")
    assert r is not None
    expected = [c.id for c in CASES.cases if empty_draft_totals(c)[0] > 0]
    assert r["cases_with_items"] == expected
    assert "16" not in expected and "1" in expected


def test_five_identical_infra_errors_in_a_row_stop_the_run(
    capsys: pytest.CaptureFixture[str], run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    fake.llm_error = (502, "provider_unavailable")  # e.g. the gateway has no Anthropic key
    code, r = run("--yes")
    err = capsys.readouterr().err
    assert code == 1 and r is not None and r["incomplete"]
    assert [e["error"] for e in r["extraction"]] == ["provider_unavailable"] * 5
    assert r["stopped"] == {"reason": "repeated_error", "code": "provider_unavailable"}
    assert "provider_unavailable" in err and "gateway.log" in err
    assert (tmp_path / "report.md").exists()


def test_different_infra_codes_or_model_failures_do_not_stop_the_run(
    clock: FakeClock, tmp_path: Path
) -> None:
    calls = {"n": 0}
    codes = ("provider_unavailable", "provider_unavailable", "provider_bad_output")

    def mixed(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/v1/llm/messages":
            return httpx.Response(200, json={"settled_usd": 0})
        calls["n"] += 1
        return envelope(502, codes[calls["n"] % len(codes)])

    code = main(
        ["--yes", "--out", str(tmp_path), "--matrix", "haiku"],
        transport=httpx.MockTransport(mixed),
        clock=clock,
        sleep=clock.sleep,
        environ={"AG_TRIAL_KEY": TRIAL_KEY},
    )
    r = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert code == 0 and not r["incomplete"] and len(r["extraction"]) == len(CASES.cases)


def empty_draft_totals(case: TurnCase) -> tuple[int, int]:
    start, declined, _ = start_state(CASES, case)
    g = run_module.grade_turn(case, start, Draft(), CASES.vocabulary, start_declined=declined)
    return g.fields_total, g.required_total


def test_every_row_carries_its_turn_totals(run: Runner) -> None:
    _, r = run("--yes")
    assert r is not None
    for row in r["extraction"]:
        assert (row["fields_total"], row["required_total"]) == (
            row["grade"]["fields_total"],
            row["grade"]["required_total"],
        )


def test_error_rows_carry_the_totals_of_the_turn_they_failed(
    run: Runner, fake: FakeGateway
) -> None:
    fake.llm_error = (502, "provider_bad_output")
    _, r = run("--yes")
    assert r is not None
    by_case = {c.id: c for c in CASES.cases}
    for row in r["extraction"]:
        assert row["grade"] is None
        totals = (row["fields_total"], row["required_total"])
        assert totals == empty_draft_totals(by_case[row["case_id"]])
    assert sum(row["fields_total"] for row in r["extraction"]) > 0


def test_good_rows_have_no_failure(run: Runner) -> None:
    _, r = run("--yes")
    assert r is not None
    assert all(row["failure"] is None and "billed" not in row for row in r["extraction"])


def test_speech_errors_are_infra_failures(run: Runner, fake: FakeGateway, tmp_path: Path) -> None:
    fake.unreachable_after = 1  # the first speech call answers, then the gateway is gone
    bundle = make_bundle(tmp_path, audio_for=("1", "2"))
    run("--yes", "--bundle", str(bundle), "--speech", "openai")
    r = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert [s["failure"] for s in r["speech"]] == [None, "infra"]


def test_a_yes_run_will_not_replace_results_without_overwrite(
    capsys: pytest.CaptureFixture[str], run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    (tmp_path / "results.json").write_text('{"earlier": true}', encoding="utf-8")
    code, r = run("--yes")
    assert code == 2 and r == {"earlier": True} and fake.requests == []
    assert "--overwrite" in capsys.readouterr().err
    code, r = run("--yes", "--overwrite")
    assert code == 0 and r is not None and len(r["extraction"]) == len(CASES.cases)


def test_three_unreachable_calls_in_a_row_stop_the_run(
    capsys: pytest.CaptureFixture[str], run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    fake.unreachable_after = 1
    code, r = run("--yes")
    assert code == 1 and r is not None and r["incomplete"]
    assert [e["error"] for e in r["extraction"]] == [
        None,
        "unreachable",
        "unreachable",
        "unreachable",
    ]
    assert (tmp_path / "report.md").exists()
    assert "stopped answering" in capsys.readouterr().err


def test_an_answered_call_resets_the_unreachable_count(clock: FakeClock, tmp_path: Path) -> None:
    calls = {"n": 0}
    answering = FakeGateway()

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] % 3 == 1:  # calls 1, 4, 7, ... answer; two in a row fail between them
            return answering.handler(request)
        raise httpx.ConnectError("refused", request=request)

    code = main(
        ["--yes", "--out", str(tmp_path), "--matrix", "haiku"],
        transport=httpx.MockTransport(flaky),
        clock=clock,
        sleep=clock.sleep,
        environ={"AG_TRIAL_KEY": TRIAL_KEY},
    )
    r = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert code == 0 and not r["incomplete"] and len(r["extraction"]) == len(CASES.cases)
    assert sum(e["error"] == "unreachable" for e in r["extraction"]) > len(CASES.cases) // 2


def test_a_call_error_is_recorded_and_graded_nothing(run: Runner, fake: FakeGateway) -> None:
    fake.llm_error = (502, "provider_bad_output")
    code, r = run("--yes")
    assert code == 0 and r is not None
    assert all(e["error"] == "provider_bad_output" and e["grade"] is None for e in r["extraction"])
    assert all(e["cost_usd"] == "0" for e in r["extraction"])


def test_a_crash_mid_run_keeps_the_rows_before_it(
    run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    fake.crash_after = 2
    with pytest.raises(RuntimeError):
        run("--yes")
    r = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert len(r["extraction"]) == 2
    assert not list(tmp_path.glob("*.tmp"))


def test_results_carry_the_prompt_hash(run: Runner) -> None:
    _, r = run("--yes")
    expected = hashlib.sha256(
        (SYSTEM_PROMPT + json.dumps(OUTPUT_SCHEMA, sort_keys=True)).encode("utf-8")
    ).hexdigest()
    assert r is not None and r["prompt_sha256"] == expected


def test_results_carry_the_month_usage(run: Runner, fake: FakeGateway) -> None:
    _, r = run("--yes")
    assert r is not None and r["usage"]["settled_usd"] == 0.42
    usage = [q for q in fake.requests if q.url.path == "/v1/usage"]
    assert len(usage) == 1 and re.fullmatch(r"\d{4}-\d{2}", usage[0].url.params["period"])


def test_key_never_printed(
    capsys: pytest.CaptureFixture[str], run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    run()
    bundle = make_bundle(tmp_path, audio_for=("1",))
    run("--yes", "--bundle", str(bundle), "--speech", "openai")
    fake.unreachable = True
    run("--yes", "--overwrite")
    captured = capsys.readouterr()
    assert TRIAL_KEY not in captured.out + captured.err
    assert TRIAL_KEY not in (tmp_path / "results.json").read_text(encoding="utf-8")
    assert TRIAL_KEY not in (tmp_path / "report.md").read_text(encoding="utf-8")
    for request in fake.requests:
        assert TRIAL_KEY.encode() not in request.content and TRIAL_KEY not in str(request.url)


def test_an_unreachable_gateway_exits_2_naming_the_url(
    capsys: pytest.CaptureFixture[str], run: Runner, fake: FakeGateway
) -> None:
    fake.unreachable = True
    code, results = run("--yes", "--gateway", GATEWAY)
    err = capsys.readouterr().err
    assert code == 2 and GATEWAY in err and results is None
    assert len(fake.requests) == 1


def test_a_refused_key_exits_2(
    capsys: pytest.CaptureFixture[str], run: Runner, fake: FakeGateway
) -> None:
    fake.llm_error = (401, "auth.unauthenticated")
    code, _ = run("--yes")
    assert code == 2 and "AG_TRIAL_KEY" in capsys.readouterr().err
    assert len(fake.llm_bodies) == 1


def test_speech_runs_first_through_every_provider(
    run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    bundle = make_bundle(tmp_path, without_transcript_for=("3",), audio_for=("1", "2"))
    _, r = run("--yes", "--bundle", str(bundle), "--speech", "openai,elevenlabs")
    assert r is not None
    assert [q.url.path for q in fake.requests[:4]] == ["/v1/speech/transcribe"] * 4
    rows = {(s["case_id"], s["provider"]): s for s in r["speech"]}
    assert set(rows) == {(c, p) for c in ("1", "2") for p in ("openai", "elevenlabs")}
    one = rows[("1", "openai")]
    assert one["cer"] == cer(SAY["1"], SPEECH_TEXT) and one["error"] is None
    assert one["cost_usd"] == "0.00035" and one["seconds"] == 3.5
    form = fake.speech_requests[0].content
    assert b'name="use_case"\r\n\r\neval' in form and b'name="end_user_id"\r\n\r\ntrial' in form
    assert b'name="language"\r\n\r\nar' in form and AUDIO in form
    browser = {b["case_id"]: b["cer"] for b in r["browser_speech"]}
    assert set(browser) == set(SAY) - {"3"}
    assert browser["1"] == cer(SAY["1"], SAY["1"] + " يعني")


def test_start_declined_comes_from_start_state(
    run: Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = {name: "empty" for name in ("strength", "profession")}
    cases = [
        {"id": "a", "say": "ضيف كريم ومعرفش شغلته", "expect": {"nameAr": ["كريم"], **empty}}
        | {"declined": ["profession"]},
        {
            "id": "b",
            "say": "علاقتنا قوية",
            "start_from": "a",
            "history_reply": "تمام.",
            "expect": {"strength": ["strong"]},
        },
    ]
    path = tmp_path / "cases.yaml"
    vocabulary = {"skills": [], "industries": []}
    path.write_text(yaml.safe_dump({"vocabulary": vocabulary, "cases": cases}), encoding="utf-8")
    loaded = load_cases(path)

    seen: dict[str, list[str]] = {}
    real = run_module.grade_turn

    def spy(
        case: TurnCase, start: FormState, draft: Draft, vocabulary: Vocabulary, **kwargs: list[str]
    ) -> TurnGrade:
        seen[case.id] = list(kwargs["start_declined"])
        return real(case, start, draft, vocabulary, **kwargs)

    monkeypatch.setattr(run_module, "grade_turn", spy)
    run("--yes", cases_path=path)
    assert seen == {c.id: start_state(loaded, c)[1] for c in loaded.cases}
    assert seen["b"] == ["profession"]


# --- the client -----------------------------------------------------------------------------------


def client(fake: FakeGateway, clock: FakeClock) -> GatewayClient:
    return GatewayClient(GATEWAY, TRIAL_KEY, fake.transport, clock=clock, sleep=clock.sleep)


def complete(c: GatewayClient) -> CallResult:
    return c.complete(
        model="claude-haiku-4-5",
        effort=None,
        system="s",
        context="{}",
        messages=[{"role": "user", "content": "hi"}],
        schema=OUTPUT_SCHEMA,
    )


def test_the_51st_call_within_a_minute_waits(fake: FakeGateway, clock: FakeClock) -> None:
    c = client(fake, clock)
    for _ in range(50):
        complete(c)
    assert clock.sleeps == []
    c.transcribe(audio=AUDIO, mime="audio/webm", provider="openai")  # another endpoint's budget
    assert clock.sleeps == []
    complete(c)
    assert clock.sleeps == [60.0]


def test_calls_spread_over_a_minute_never_wait(fake: FakeGateway, clock: FakeClock) -> None:
    c = client(fake, clock)
    for _ in range(120):
        complete(c)
        clock.now += 1.3  # 46 a minute
    assert clock.sleeps == []


def test_rate_limited_is_retried_once_after_a_minute(fake: FakeGateway, clock: FakeClock) -> None:
    fake.rate_limited = 1
    result = complete(client(fake, clock))
    assert result.error is None and result.output == GOOD_OUTPUT
    assert clock.sleeps == [60.0] and len(fake.requests) == 2


def test_rate_limited_twice_is_an_error(fake: FakeGateway, clock: FakeClock) -> None:
    fake.rate_limited = 2
    result = complete(client(fake, clock))
    assert result.error == "rate_limited" and result.output is None
    assert result.cost_usd == Decimal(0)
    assert clock.sleeps == [60.0] and len(fake.requests) == 2


def test_budget_exhausted_raises(fake: FakeGateway, clock: FakeClock) -> None:
    fake.budget_after = 0
    with pytest.raises(BudgetExhausted):
        complete(client(fake, clock))


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (envelope(502, "provider_unavailable"), "provider_unavailable"),
        (envelope(422, "model_not_allowed"), "model_not_allowed"),
        (httpx.Response(500, text="oops"), "http_500"),
        (httpx.Response(200, text="not json"), "bad_response"),
        (httpx.Response(200, json={"output": {}}), "bad_response"),
    ],
)
def test_other_failures_come_back_as_codes(
    clock: FakeClock, response: httpx.Response, code: str
) -> None:
    transport = httpx.MockTransport(lambda _request: response)
    c = GatewayClient(GATEWAY, TRIAL_KEY, transport, clock=clock, sleep=clock.sleep)
    assert complete(c).error == code
    assert c.transcribe(audio=AUDIO, mime="audio/webm", provider="openai").error == code


def test_transport_errors_are_unreachable(fake: FakeGateway, clock: FakeClock) -> None:
    fake.unreachable = True
    c = client(fake, clock)
    assert complete(c).error == "unreachable"
    assert c.transcribe(audio=AUDIO, mime="audio/webm", provider="openai").error == "unreachable"


def test_a_slow_answer_is_a_timeout(clock: FakeClock) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    c = GatewayClient(GATEWAY, TRIAL_KEY, httpx.MockTransport(slow), clock=clock, sleep=clock.sleep)
    assert complete(c).error == "timeout"


def test_the_client_times_out_after_90_seconds(fake: FakeGateway, clock: FakeClock) -> None:
    assert client(fake, clock).timeout == 90.0


def test_latency_is_measured_with_the_clock(clock: FakeClock) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        clock.now += 2.5
        return httpx.Response(200, json={"output": GOOD_OUTPUT, "cost_usd": 0.002})

    c = GatewayClient(
        GATEWAY, TRIAL_KEY, httpx.MockTransport(handler), clock=clock, sleep=clock.sleep
    )
    result = complete(c)
    assert result.latency_s == 2.5 and result.cost_usd == Decimal("0.002")


# --- review fixes ---------------------------------------------------------------------------------


def test_a_grading_exception_keeps_the_paid_answer_and_the_row(
    run: Runner, fake: FakeGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.output = {"changes": {"nameAr": "كريم"}, "reply": "تمام.", "declined": []}
    real = run_module.grade_turn

    def broken(
        case: TurnCase, start: FormState, draft: Draft, vocabulary: Vocabulary, **kwargs: list[str]
    ) -> TurnGrade:
        if draft.changes:  # the model's answer; an empty draft (the turn's totals) still grades
            raise KeyError("secret value from the answer")
        return real(case, start, draft, vocabulary, **kwargs)

    monkeypatch.setattr(run_module, "grade_turn", broken)
    code, r = run("--yes")
    assert code == 0 and r is not None and len(r["extraction"]) == len(CASES.cases)
    by_case = {c.id: c for c in CASES.cases}
    for row in r["extraction"]:
        assert row["draft"]["changes"] == {"nameAr": "كريم"}  # the paid answer is kept
        assert row["grade"] is None and row["error"] is None
        assert row["grade_error"] == "KeyError" and row["failure"] == "model"
        totals = (row["fields_total"], row["required_total"])
        assert totals == empty_draft_totals(by_case[row["case_id"]])
    text = (tmp_path / "results.json").read_text(encoding="utf-8")
    assert "secret value" not in text
    # The report counts each one as a failed turn of the model.
    (written,) = summarise(r).extraction.values()
    assert written.model_errors == len(CASES.cases) and written.fields_correct == 0
    assert written.fields_total == sum(row["fields_total"] for row in r["extraction"])


def test_a_budget_stop_before_the_first_browser_turn_gives_no_written_pick(
    run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    last = CASES.cases[-1].id
    others = tuple(c.id for c in CASES.cases[:-1])
    bundle = make_bundle(tmp_path, without_transcript_for=others)
    fake.budget_after = len(
        CASES.cases
    )  # every written turn, then the budget stops the browser one
    code, r = run("--yes", "--bundle", str(bundle))
    assert code == 1 and r is not None and r["incomplete"]
    assert {row["source"] for row in r["extraction"]} == {"written"}
    assert r["planned_sources"] == ["written", "browser"]
    assert r["planned_browser_cases"] == [last]
    assert r["case_ids"] == [c.id for c in CASES.cases]
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    p = text.split("## Pick")[1]
    assert "**Choice:** —" in p and "No recordings" not in text
    assert "browser extraction planned but not run — re-run" in p


def test_the_plan_prices_speech_at_speech_price(
    capsys: pytest.CaptureFixture[str], run: Runner, tmp_path: Path
) -> None:
    bundle = make_bundle(tmp_path, audio_for=("1", "2", "3", "4"))
    run("--bundle", str(bundle), "--speech", "openai")
    out = capsys.readouterr().out
    # 4 recordings x 60 s at the default placeholder $0.006 a minute
    assert "speech $0.03 at a placeholder price of $0.006 a minute" in out
    run("--bundle", str(bundle), "--speech", "openai", "--speech-price", "0.05")
    out = capsys.readouterr().out
    assert "speech $0.20 at $0.05 a minute (--speech-price)" in out and "placeholder" not in out


@pytest.mark.parametrize("price", ["-1", "abc", "nan"])
def test_a_bad_speech_price_is_an_argument_error(run: Runner, price: str) -> None:
    with pytest.raises(SystemExit) as exited:
        run("--speech-price", price)
    assert exited.value.code == 2


def test_the_readme_says_which_speech_rate_bills_and_which_estimates() -> None:
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    assert "the runner's cost numbers for speech come from it" not in readme
    assert "--speech-price" in readme and "pricing.speech.openai" in readme


def test_a_second_run_on_the_same_out_dir_refuses_and_overwrites_nothing(
    capsys: pytest.CaptureFixture[str], clock: FakeClock, tmp_path: Path
) -> None:
    first = FakeGateway()
    second = FakeGateway()
    codes: list[int] = []
    argv = ["--yes", "--out", str(tmp_path), "--matrix", "haiku"]
    env = {"AG_TRIAL_KEY": TRIAL_KEY}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/llm/messages" and len(first.llm_bodies) == 3 and not codes:
            # The first run is mid-way (3 answers saved): a second run starts on the same dir.
            lock = json.loads((tmp_path / ".run.lock").read_text(encoding="utf-8"))
            assert lock["pid"] > 0 and lock["started_at"]
            codes.append(
                main(argv, transport=second.transport, clock=clock, sleep=clock.sleep, environ=env)
            )
            codes.append(
                main(
                    [*argv, "--overwrite"],
                    transport=second.transport,
                    clock=clock,
                    sleep=clock.sleep,
                    environ=env,
                )
            )
        return first.handler(request)

    code = main(
        argv, transport=httpx.MockTransport(handler), clock=clock, sleep=clock.sleep, environ=env
    )
    assert codes == [2, 2] and second.requests == []
    assert code == 0
    r = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert len(r["extraction"]) == len(CASES.cases)  # the first run's answers, all of them
    err = capsys.readouterr().err
    assert ".run.lock" in err and "another run" in err.lower()
    assert not (tmp_path / ".run.lock").exists()  # released at the end


def test_a_stale_lock_refuses_and_says_how_to_clear_it(
    capsys: pytest.CaptureFixture[str], run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    (tmp_path / ".run.lock").write_text('{"pid": 1, "started_at": "x"}', encoding="utf-8")
    code, r = run("--yes", "--overwrite")
    assert code == 2 and r is None and fake.requests == []
    err = capsys.readouterr().err
    assert "rm " in err and ".run.lock" in err
    assert (tmp_path / ".run.lock").exists()  # someone else's: never removed by the refusal


def test_the_lock_is_released_on_a_refusal_and_on_a_crash(
    run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    code, _ = run("--yes", environ={})  # no key
    assert code == 2 and not (tmp_path / ".run.lock").exists()
    fake.crash_after = 2
    with pytest.raises(RuntimeError):
        run("--yes")
    assert not (tmp_path / ".run.lock").exists()


def test_the_plan_takes_no_lock(run: Runner, tmp_path: Path) -> None:
    (tmp_path / ".run.lock").write_text("{}", encoding="utf-8")
    code, _ = run()
    assert code == 0


def test_each_checkpoint_goes_through_its_own_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    moved: list[tuple[Path, Path]] = []
    real = run_module.os.replace

    def spy(src: str | Path, dst: str | Path) -> None:
        moved.append((Path(src), Path(dst)))
        real(src, dst)

    monkeypatch.setattr(run_module.os, "replace", spy)
    path = tmp_path / "results.json"
    run_module.save_results({"n": 1}, path)
    run_module.save_results({"n": 2}, path)
    (a, _), (b, _) = moved
    assert a != b and a.parent == b.parent == tmp_path
    assert json.loads(path.read_text(encoding="utf-8")) == {"n": 2}
    assert not list(tmp_path.glob("*.tmp"))


def test_a_grading_exception_on_an_infra_error_row_keeps_it_infra(
    run: Runner, fake: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.llm_error = (422, "model_not_allowed")

    def broken(*_args: object, **_kwargs: object) -> TurnGrade:
        raise ValueError("x")

    monkeypatch.setattr(run_module, "_grade", broken)  # the turn's grading only
    _, r = run("--yes")
    assert r is not None
    row = r["extraction"][0]
    assert row["failure"] == "infra" and row["grade_error"] == "ValueError"
    assert (row["fields_total"], row["required_total"]) == (0, 0)


# --- the card trial: cases with photos ------------------------------------------------------------


def jpeg(width: int, height: int) -> bytes:
    frame = b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03" + bytes(9)
    return b"\xff\xd8\xff\xc0" + (len(frame) + 2).to_bytes(2, "big") + frame + b"\xff\xd9"


FRONT, BACK = jpeg(1600, 1000), jpeg(1200, 800)
CARD_OUTPUT = {
    "changes": {"nameLatin": "Karim Samir"},
    "reply": "Ready to check.",
    "declined": [],
}


def cards_file(tmp_path: Path, *, mode: str = "add") -> Path:
    """A cards folder (two photos and a cards.yaml with one case) away from the run's --out."""
    folder = tmp_path / "cards"
    folder.mkdir()
    (folder / "front.jpg").write_bytes(FRONT)
    (folder / "back.jpg").write_bytes(BACK)
    case = {
        "id": "card-1",
        "images": ["front.jpg", "back.jpg"],
        "mode": mode,
        "expect": {name: "any" for name in FormState.model_fields if name != "connectedToAdmin"}
        | {"nameLatin": ["Karim Samir"]},
    }
    path = folder / "cards.yaml"
    doc = {"vocabulary": {"skills": [], "industries": []}, "cases": [case]}
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    return path


def card_jobs(
    cards: Path, matrix: str = "haiku", today: date | None = None
) -> list[run_module.Job]:
    return run_module._plan(CASES, {}, run_module._matrix(matrix), load_cases(cards), today)


def test_a_card_case_plans_one_card_job_per_setting(tmp_path: Path) -> None:
    jobs = card_jobs(cards_file(tmp_path), "haiku,sonnet-low")
    mine = [j for j in jobs if j.source == run_module.CARD]
    assert [(j.setting.name, j.case.id) for j in mine] == [
        ("haiku", "card-1"),
        ("sonnet-low", "card-1"),
    ]
    assert not [j for j in jobs if j.source == run_module.CARD and j.case.id != "card-1"]


def test_a_card_job_sends_the_card_prompt_and_two_image_blocks_then_the_text(
    tmp_path: Path,
) -> None:
    (job,) = [j for j in card_jobs(cards_file(tmp_path)) if j.source == run_module.CARD]
    assert job.system == CARD_SYSTEM_PROMPT
    (message,) = job.messages
    kinds = [block["type"] for block in message["content"]]
    assert kinds == ["image", "image", "text"]
    assert base64.b64decode(message["content"][0]["data"]) == FRONT
    assert base64.b64decode(message["content"][1]["data"]) == BACK
    assert message["content"][0]["media_type"] == "image/jpeg"
    assert "mode: add" in message["content"][2]["text"]


def test_the_request_to_the_gateway_carries_the_card_prompt_and_the_photos(
    run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    fake.output = CARD_OUTPUT
    code, results = run("--yes", "--cards", str(cards_file(tmp_path)), "--cards-only")
    assert code == 0 and results is not None
    (body,) = fake.llm_bodies
    assert body["system"] == CARD_SYSTEM_PROMPT and body["output_schema"] == OUTPUT_SCHEMA
    (message,) = body["messages"]
    assert [b["type"] for b in message["content"]] == ["image", "image", "text"]
    assert body["context"] and json.loads(body["context"])["form"]["nameLatin"] == ""
    (row,) = results["extraction"]
    assert row["source"] == "card" and row["case_id"] == "card-1"
    assert row["grade"] is not None and row["grade"]["fields_correct"] == 1
    assert results["sources"] == ["card"] and results["planned_card_cases"] == ["card-1"]


def test_without_cards_there_are_no_card_jobs(run: Runner, fake: FakeGateway) -> None:
    _, results = run("--yes")
    assert results is not None and {r["source"] for r in results["extraction"]} == {"written"}
    assert all(b["system"] == SYSTEM_PROMPT for b in fake.llm_bodies)


def test_cards_join_the_voice_cases_in_one_run(
    run: Runner, fake: FakeGateway, tmp_path: Path
) -> None:
    fake.output = CARD_OUTPUT
    _, results = run("--yes", "--cards", str(cards_file(tmp_path)))
    assert results is not None
    assert [r["source"] for r in results["extraction"]].count("card") == 1
    assert len(results["extraction"]) == len(CASES.cases) + 1
    assert results["sources"] == ["written", "card"]


def test_cards_only_needs_cards(run: Runner) -> None:
    with pytest.raises(SystemExit):
        run("--cards-only")


def test_an_update_card_job_says_so_and_starts_from_the_saved_person(tmp_path: Path) -> None:
    path = cards_file(tmp_path, mode="update")
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    saved = {"id": "saved", "say": "ضيف كريم.", "expect": dict(doc["cases"][0]["expect"])}
    doc["cases"] = [saved, {**doc["cases"][0], "start_from": "saved"}]
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    (job,) = [j for j in card_jobs(path) if j.source == run_module.CARD]
    assert "mode: update" in job.messages[0]["content"][-1]["text"]
    assert job.start.nameLatin == "Karim Samir"


def test_a_card_job_is_priced_with_its_photos_and_not_their_base64(tmp_path: Path) -> None:
    (job,) = [j for j in card_jobs(cards_file(tmp_path)) if j.source == run_module.CARD]
    # 1600x1000 and 1200x800 fit 1568 px after scaling: 1568 x 980 and 1200 x 800 / 750 tokens.
    assert job.image_tokens == 2049 + 1280
    assert job.uncached_bytes() < 20_000  # the context and the text: no 2 x base64 of a photo
    price = PRICES["claude-haiku-4-5"]
    plain = call_worst_case(price, job.input_bytes())
    assert call_worst_case(price, job.input_bytes(), job.image_tokens) - plain == (
        Decimal(job.image_tokens) * price.cache_write / 1_000_000
    )


def test_the_plan_counts_card_calls(
    capsys: pytest.CaptureFixture[str], run: Runner, tmp_path: Path
) -> None:
    code, _ = run("--cards", str(cards_file(tmp_path)), "--cards-only")
    out = capsys.readouterr().out
    assert code == 0 and "1 extraction calls" in out and "worst case" in out


def test_a_bad_cards_file_exits_2(
    capsys: pytest.CaptureFixture[str], run: Runner, tmp_path: Path
) -> None:
    path = cards_file(tmp_path)
    (path.parent / "back.jpg").unlink()
    code, _ = run("--yes", "--cards", str(path))
    assert code == 2 and "back.jpg" in capsys.readouterr().err


def test_the_card_input_hash_ignores_the_date_and_follows_the_photos(tmp_path: Path) -> None:
    path = cards_file(tmp_path)
    first = card_jobs(path, today=date(2026, 12, 7))[-1].input_sha256()
    # Another day: the message's text changes, the hash does not.
    other_day = card_jobs(path, today=date(2027, 1, 9))[-1]
    assert "2027-01-09" in other_day.messages[0]["content"][-1]["text"]
    assert other_day.input_sha256() == first
    (path.parent / "back.jpg").write_bytes(jpeg(1200, 801))
    assert card_jobs(path)[-1].input_sha256() != first


def test_nothing_the_run_writes_or_prints_holds_a_photo(
    run: Runner, fake: FakeGateway, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.output = CARD_OUTPUT
    cards = cards_file(tmp_path)
    run("--yes", "--cards", str(cards), "--cards-only")
    out = capsys.readouterr()
    written = [tmp_path / "results.json", tmp_path / "report.md"]
    seen = out.out + out.err + "".join(p.read_text(encoding="utf-8") for p in written)
    for photo in (FRONT, BACK):
        encoded = base64.b64encode(photo).decode("ascii")
        assert encoded not in seen and encoded[:24] not in seen
    # ...while the request did carry them, so the check above is not vacuous.
    assert base64.b64encode(FRONT).decode("ascii") in json.dumps(fake.llm_bodies)
