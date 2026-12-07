# No `from __future__ import annotations`: SlowAPI's wrapper has its own module globals, so FastAPI
# could not resolve this endpoint's string annotations.
import base64
import binascii
import json
import logging
from collections.abc import Mapping
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from assistant_gateway import ledger
from assistant_gateway.auth import AppContext, current_app, use_case_of
from assistant_gateway.config import PER_REQUEST, Effort, UseCaseConfig
from assistant_gateway.errors import GatewayError
from assistant_gateway.images import UnsupportedImage, image_size, image_tokens
from assistant_gateway.logging import get_trace_id
from assistant_gateway.pricing import ModelPrice, llm_cost, llm_worst_case
from assistant_gateway.providers import ProviderRejected, ProviderUncertain
from assistant_gateway.providers.llm import LlmProvider, LlmResult
from assistant_gateway.rate_limit import app_rate_limit
from assistant_gateway.routes.common import (
    BudgetOut,
    EndUserId,
    close_entry,
    gateway_config,
    ledger_connection,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/llm", tags=["llm"])


class TextBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["text"]
    text: str = Field(min_length=1, max_length=20_000)


class ImageBlock(BaseModel):
    """One image, base64 in `data`. Its size and header are checked by the route."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["image"]
    media_type: Literal["image/jpeg", "image/png", "image/webp"]
    data: str = Field(min_length=1)


type ContentBlock = Annotated[TextBlock | ImageBlock, Field(discriminator="type")]


class LlmMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    # A plain string, or blocks. Images are allowed only in the last message, from the user.
    content: (
        Annotated[str, Field(min_length=1, max_length=20_000)]
        | Annotated[list[ContentBlock], Field(min_length=1, max_length=10)]
    )


class LlmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    use_case: str = Field(min_length=1)
    end_user_id: EndUserId
    system: str = Field(min_length=1)
    context: str | None = None
    messages: list[LlmMessage] = Field(min_length=1, max_length=40)
    output_schema: dict[str, Any] | None = None
    model: str | None = None
    # Like `model`, honoured only on a per-request use case and ignored on a fixed one.
    effort: Effort | None = None


class UsageOut(BaseModel):
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int


class LlmResponse(BaseModel):
    output: Any
    model: str
    usage: UsageOut
    cost_usd: float
    budget: BudgetOut


def get_llm(request: Request) -> LlmProvider:
    llm: LlmProvider = request.app.state.llm
    return llm


@router.post("/messages", response_model=LlmResponse)
@app_rate_limit
def post_messages(
    request: Request,  # SlowAPI reads the request to key the limit
    body: LlmRequest,
    ctx: Annotated[AppContext, Depends(current_app)],
    llm: Annotated[LlmProvider, Depends(get_llm)],
) -> LlmResponse:
    """One metered Claude call: reserve the worst case, call, then settle what it really cost."""
    case = use_case_of(ctx, body.use_case)
    pricing = gateway_config(request).pricing
    model = _resolve_model(pricing, case.model, body.model)
    price = pricing[model]

    # Images are checked before anything is reserved; each counts as its token estimate.
    tokens = _image_tokens(body.messages, case)
    sent = [body.system, *([body.context] if body.context else []), *_texts(body.messages)]
    if sum(len(part) for part in sent) > case.max_input_chars:
        raise GatewayError(413, "input_too_large", "The request text is too long.")
    # One token per byte, as llm_worst_case counts them; an image's tokens count the same way.
    input_bytes = sum(len(part.encode("utf-8")) for part in sent) + tokens
    if body.output_schema is not None:
        input_bytes += len(json.dumps(body.output_schema).encode("utf-8"))

    outcome = _Outcome(app=ctx.name, use_case=body.use_case, model=model)
    try:
        with ledger_connection() as conn:
            entry = ledger.reserve(
                conn,
                app=ctx.name,
                use_case=body.use_case,
                end_user_id=body.end_user_id,
                kind="llm",
                model=model,
                amount=llm_worst_case(price, input_bytes, case.max_output_tokens),
                caps=ledger.Caps.for_use_case(ctx.config, case),
                tz=ctx.config.timezone,
            )
    except ledger.BudgetExhausted as exhausted:
        outcome.fail(429, "budget_exhausted")
        raise GatewayError(
            429, "budget_exhausted", "The budget is used up.", details={"cap": exhausted.cap}
        ) from None

    try:
        result = llm.complete(
            model=model,
            system=body.system,
            context=body.context,
            messages=map_content(body.messages),
            output_schema=body.output_schema,
            max_output_tokens=case.max_output_tokens,
            effort=_resolve_effort(case, body.effort),
        )
    except ProviderRejected as rejected:
        close_entry(entry, "release", rejected.code)
        outcome.fail(502, "provider_unavailable")
        raise _unavailable() from None
    except ProviderUncertain as uncertain:
        # It may have been billed: the reservation keeps counting.
        close_entry(entry, "mark_unknown", uncertain.code)
        outcome.fail(502, "provider_unavailable")
        raise _unavailable() from None
    except Exception:
        close_entry(entry, "mark_unknown", "internal_error")
        outcome.fail(500, "internal_error")
        raise

    cost = llm_cost(price, result.usage)
    problem = _output_problem(result, expect_json=body.output_schema is not None)
    with ledger_connection() as conn:
        ledger.settle(
            conn,
            entry,
            actual_usd=cost,
            usage=result.usage,
            error_code=problem[1] if problem else None,
        )
        snap = ledger.snapshot(
            conn,
            app=ctx.name,
            cap_usd=ctx.config.budget.monthly_cap_usd,
            warn_at=ctx.config.budget.warn_at,
            tz=ctx.config.timezone,
        )
    if problem is not None:
        outcome.fail(502, problem[1], cost)
        raise GatewayError(502, problem[1], problem[0])

    outcome.done(cost)
    return LlmResponse(
        output=json.loads(result.text) if body.output_schema is not None else result.text,
        model=model,
        usage=UsageOut(
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            cache_read_input_tokens=result.usage.cache_read_input_tokens,
            cache_creation_input_tokens=result.usage.cache_creation_input_tokens,
        ),
        cost_usd=float(cost),
        budget=BudgetOut(
            used_usd=float(snap.used_usd), cap_usd=float(snap.cap_usd), warning=snap.warning
        ),
    )


def map_content(messages: list[LlmMessage]) -> list[dict[str, Any]]:
    """The messages as the provider takes them: a string as it is, blocks in Anthropic's shape."""
    return [{"role": m.role, "content": _provider_content(m.content)} for m in messages]


def _provider_content(
    content: str | list[TextBlock | ImageBlock],
) -> str | list[dict[str, Any]]:
    if isinstance(content, str):
        return content
    return [
        {"type": "text", "text": block.text}
        if isinstance(block, TextBlock)
        else {
            "type": "image",
            "source": {"type": "base64", "media_type": block.media_type, "data": block.data},
        }
        for block in content
    ]


def _texts(messages: list[LlmMessage]) -> list[str]:
    """The text the request sends in its messages: plain strings and text blocks, not images."""
    texts: list[str] = []
    for m in messages:
        if isinstance(m.content, str):
            texts.append(m.content)
        else:
            texts.extend(b.text for b in m.content if isinstance(b, TextBlock))
    return texts


def _image_tokens(messages: list[LlmMessage], case: UseCaseConfig) -> int:
    """The token estimate of the request's images, refusing any the use case does not take.

    422 images_not_allowed: images on a use case without them, too many, or anywhere but the
    last message (which must be the user's). 413 input_too_large: an image over
    max_image_bytes once decoded. 415 unsupported_image: not base64, or a header that is not
    the named type with a readable size.
    """
    placed = [
        (i, b)
        for i, m in enumerate(messages)
        if not isinstance(m.content, str)
        for b in m.content
        if isinstance(b, ImageBlock)
    ]
    if not placed:
        return 0
    if case.max_images == 0:
        raise GatewayError(422, "images_not_allowed", "This use case does not take images.")
    if len(placed) > case.max_images:
        raise GatewayError(422, "images_not_allowed", "The request has too many images.")
    last = len(messages) - 1
    if messages[last].role != "user" or any(i != last for i, _ in placed):
        raise GatewayError(
            422, "images_not_allowed", "Images go only in the last message, from the user."
        )
    total = 0
    for _, block in placed:
        # Not decoded past the cap: base64 longer than the cap's encoding is over it already.
        if len(block.data) > 4 * -(-case.max_image_bytes // 3):
            raise _image_too_large()
        try:
            data = base64.b64decode(block.data, validate=True)
        except (binascii.Error, ValueError):
            raise _unsupported_image() from None
        if len(data) > case.max_image_bytes:
            raise _image_too_large()
        try:
            width, height = image_size(data, block.media_type)
        except UnsupportedImage:
            raise _unsupported_image() from None
        total += image_tokens(width, height)
    return total


def _image_too_large() -> GatewayError:
    return GatewayError(413, "input_too_large", "An image is too large.")


def _unsupported_image() -> GatewayError:
    return GatewayError(415, "unsupported_image", "The image is not supported.")


def _resolve_model(
    pricing: Mapping[str, ModelPrice], configured: str, requested: str | None
) -> str:
    """The configured model; on a per-request use case, the requested one (it must be priced)."""
    if configured != PER_REQUEST:
        return configured
    if requested is None:
        raise GatewayError(422, "model_required", "This use case needs a model in the request.")
    if requested not in pricing:
        raise GatewayError(422, "model_not_allowed", "That model is not available.")
    return requested


def _resolve_effort(case: UseCaseConfig, requested: Effort | None) -> Effort | None:
    """The configured effort; on a per-request use case, the requested one when there is one."""
    if case.model == PER_REQUEST and requested is not None:
        return requested
    return case.effort


def _output_problem(result: LlmResult, *, expect_json: bool) -> tuple[str, str] | None:
    """(safe message, code) when a billed call must still be answered 502, else None."""
    if result.stop_reason == "refusal":
        return "The model declined to answer.", "provider_refused"
    if result.stop_reason == "max_tokens":
        # Its own code: the use case's max_output_tokens (thinking included) was too small.
        return "The answer was cut off at the output limit.", "provider_truncated"
    if expect_json:
        try:
            json.loads(result.text)
        except ValueError:
            return "The answer was not valid JSON.", "provider_bad_output"
    return None


def _unavailable() -> GatewayError:
    return GatewayError(502, "provider_unavailable", "The model provider is unavailable.")


class _Outcome:
    """One log line per call: identifiers, status, code and cost. Never request or answer text."""

    def __init__(self, *, app: str, use_case: str, model: str) -> None:
        self._fields: dict[str, object] = {"app": app, "use_case": use_case, "model": model}

    def fail(self, status: int, code: str, cost: Decimal | None = None) -> None:
        self._log(status, code, cost)

    def done(self, cost: Decimal) -> None:
        self._log(200, None, cost)

    def _log(self, status: int, code: str | None, cost: Decimal | None) -> None:
        logger.info(
            "llm call",
            extra={
                **self._fields,
                "status": status,
                "error_code": code,
                "cost_usd": float(cost) if cost is not None else None,
                "trace_id": get_trace_id(),
            },
        )
