"""The only file that talks to a language model, so limits, retries and cost are counted in one place."""

import math
import os
import time
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from answer_desk import settings


@dataclass
class ModelReply:
    """The checked reply, plus everything it cost, including resends and retries."""

    data: Any = None
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0


class ModelUnavailable(Exception):
    """No usable reply. `status` is the HTTP code if there was one, `reply` holds what was still spent."""

    def __init__(self, message: str, status: int | None = None, reply: ModelReply | None = None):
        super().__init__(message)
        self.status = status
        self.reply = reply


def without_limits(schema: Any) -> Any:
    """Some hosted providers refuse length limits. Pydantic still checks them after the reply."""
    if isinstance(schema, dict):
        return {k: without_limits(v) for k, v in schema.items() if k not in ("maxLength", "maxItems")}
    if isinstance(schema, list):
        return [without_limits(item) for item in schema]
    return schema


def request_body(messages: list[dict], schema: type[BaseModel], host: str) -> dict:
    """Build one chat request in the format both model servers accept."""
    shape = schema.model_json_schema()
    if host == "gateway":
        shape = without_limits(shape)
    body = {
        "model": settings.model_name(),
        "messages": messages,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema.__name__, "strict": True, "schema": shape},
        },
    }
    if host == "gateway":
        body["reasoning_effort"] = "low"
        body["max_tokens"] = settings.GATEWAY_MAX_TOKENS
        body["providerOptions"] = {"gateway": {"caching": "auto", "disallowPromptTraining": True}}
    else:
        body |= {"temperature": 0, "seed": settings.OLLAMA_SEED, "max_tokens": settings.OLLAMA_MAX_TOKENS}
    return body


def connection(host: str, token: str | None) -> tuple[str, dict, int]:
    """Return address, headers and time limit for the chosen model server."""
    if host == "ollama":
        return f"{settings.OLLAMA_URL}/chat/completions", {}, settings.OLLAMA_SECONDS
    if host != "gateway":
        raise ModelUnavailable(f"MODEL_HOST must be ollama or gateway, not {host!r}")
    key = token or os.environ.get("AI_GATEWAY_API_KEY")
    if not key:
        raise ModelUnavailable("no AI Gateway key is available")
    return f"{settings.GATEWAY_URL}/chat/completions", {"Authorization": f"Bearer {key}"}, settings.GATEWAY_SECONDS


def retry_wait(response: httpx.Response) -> float:
    """Wait as long as the server asks, but never longer than the limit."""
    try:
        asked = float(response.headers.get("Retry-After", 1))
    except ValueError:
        asked = 1.0
    if not math.isfinite(asked):
        asked = 1.0
    return min(max(asked, 0.0), settings.MAX_RETRY_WAIT_SECONDS)


def post(url: str, headers: dict, body: dict, seconds: int) -> dict:
    """Send one request, trying once more if the server is busy or broken."""
    for attempt in (1, 2):
        try:
            response = httpx.post(url, headers=headers, json=body, timeout=seconds)
        except (httpx.HTTPError, ValueError) as error:  # ValueError: text that cannot be sent
            raise ModelUnavailable(f"the model server did not answer: {type(error).__name__}") from error
        busy = response.status_code == 429 or response.status_code >= 500
        if busy and attempt == 1:
            time.sleep(retry_wait(response))
            continue
        if response.status_code != 200:
            raise ModelUnavailable(f"the model server answered {response.status_code}", response.status_code)
        try:
            return response.json()
        except ValueError as error:
            raise ModelUnavailable("the model server sent no JSON", response.status_code) from error
    raise AssertionError("unreachable")


def add_usage(total: ModelReply, payload: dict, host: str) -> None:
    """Add the tokens and price of one reply to the running total."""
    usage = payload.get("usage") or {}
    sent, got = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
    total.input_tokens += sent
    total.output_tokens += got
    if host != "gateway":
        return
    if settings.model_name() not in settings.PRICES_PER_MILLION:
        raise ModelUnavailable(f"no price is listed in settings.py for {settings.model_name()}")
    price_in, price_out = settings.PRICES_PER_MILLION[settings.model_name()]
    total.cost_usd += (sent * price_in + got * price_out) / 1_000_000


def reply_text(payload: dict) -> str:
    """Take the text out of a reply, and refuse anything that is not a complete answer."""
    try:
        choice = payload["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError) as error:
        raise ModelUnavailable("the model server sent an unexpected reply") from error
    if choice.get("finish_reason") == "length":
        raise ModelUnavailable("the model reply was cut off")
    if message.get("refusal") or choice.get("finish_reason") == "content_filter":
        raise ModelUnavailable("the model refused to reply")
    text = (message.get("content") or "").strip()
    if not text:
        raise ModelUnavailable("the model sent an empty reply")
    return text


def read_reply(total: ModelReply, payload: dict, host: str) -> str:
    """Count the cost and take the text out. A reply of an unexpected shape is no reply."""
    try:
        add_usage(total, payload, host)
        return reply_text(payload)
    except (AttributeError, TypeError) as error:
        raise ModelUnavailable("the model server sent an unexpected reply") from error


def ask_model(messages: list[dict], schema: type[BaseModel], token: str | None = None) -> ModelReply:
    """Ask for a reply in the given shape. A wrongly shaped reply is sent back once with the error."""
    host = settings.model_host()
    total = ModelReply()
    sent = list(messages)
    started = time.monotonic()
    try:
        url, headers, seconds = connection(host, token)
        for _ in range(2):
            payload = post(url, headers, request_body(sent, schema, host), seconds)
            text = read_reply(total, payload, host)
            try:
                total.data = schema.model_validate_json(text)
                total.seconds = time.monotonic() - started
                return total
            except ValidationError as error:
                problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])
                sent += [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": f"That reply has the wrong format ({problems}). Send it again."},
                ]
        raise ModelUnavailable("the model reply did not match the required format")
    except ModelUnavailable as error:
        total.seconds = time.monotonic() - started
        error.reply = total
        raise
