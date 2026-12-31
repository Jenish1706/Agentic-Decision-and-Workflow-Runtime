"""The public web app. It can only read and answer, and it never stores or logs what visitors ask."""

import logging
import os
import threading
import time
import traceback
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from answer_desk import settings
from answer_desk.answer_agent import answer_as_dict, ask_with_trace
from answer_desk.run_evaluation import load_results
from answer_desk.search_docs import index_info, search_docs

WRONG_LENGTH = f"Write a question of {settings.QUESTION_MIN_CHARS} to {settings.QUESTION_MAX_CHARS:,} characters."
BUSY = "Too many questions are being answered right now. Try again in a minute."
UNAVAILABLE = "The model is not available right now. The saved examples still work."
FAILED = "Something went wrong. The saved examples still work."
TEST_QUERY = "read a CSV file"

log = logging.getLogger(__name__)
log.setLevel(logging.INFO)
if not logging.getLogger().handlers:
    log.addHandler(logging.StreamHandler())

running = threading.BoundedSemaphore(settings.MAX_AT_ONCE)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class Question(BaseModel):
    """The body of one request."""

    question: str


def failure_place(error: Exception) -> str:
    """Say where it broke without the message, which could hold the question or a key."""
    frame = traceback.extract_tb(error.__traceback__)[-1]
    return f"{type(error).__name__} at {os.path.basename(frame.filename)}:{frame.lineno}"


def log_question(request_id: str, length: int, status: str, started: float, trace: dict) -> None:
    """Keep what is needed to watch cost and failures, never the question itself."""
    log.info(
        "question id=%s length=%d status=%s searches=%d input_tokens=%d output_tokens=%d seconds=%.1f cost_usd=%.6f",
        request_id,
        length,
        status,
        trace.get("searches", 0),
        trace.get("input_tokens", 0),
        trace.get("output_tokens", 0),
        time.monotonic() - started,
        trace.get("cost_usd", 0.0),
    )


def answer_safely(request_id: str, question: str, token: str | None) -> tuple[int, dict]:
    """Error messages may name keys or servers, so the visitor only ever gets a fixed sentence."""
    try:
        result = answer_as_dict(ask_with_trace(question, token))
    except Exception as error:  # the outer edge: an unhandled traceback would print the message
        log.error("question id=%s failed: %s", request_id, failure_place(error))
        return 500, {"status": "error", "error": FAILED}
    if result["status"] == "model_unavailable":
        result["reason"] = UNAVAILABLE
    return 200, result


@app.post("/api/ask")
def ask(body: Question, request: Request) -> JSONResponse:
    """A plain function, so FastAPI runs it in a thread and the limit on questions at once can work."""
    started, request_id, question = time.monotonic(), uuid.uuid4().hex[:12], body.question.strip()
    if not settings.QUESTION_MIN_CHARS <= len(question) <= settings.QUESTION_MAX_CHARS:
        code, result = 422, {"status": "rejected", "error": WRONG_LENGTH}
    elif not running.acquire(blocking=False):
        code, result = 429, {"status": "busy", "error": BUSY}
    else:
        try:
            code, result = answer_safely(request_id, question, request.headers.get("x-vercel-oidc-token"))
        finally:
            running.release()
    log_question(request_id, len(question), result["status"], started, result.get("trace", {}))
    return JSONResponse(result, status_code=code)


@app.get("/api/examples")
def examples() -> list[dict]:
    """Saved answers keep the page useful when the model or the budget is unavailable."""
    return load_results().get("examples", [])


@app.get("/api/health")
def health() -> dict:
    """A deploy can lose the index or the embedding files, so this runs one real search."""
    info = {"index_version": None, "chunks": 0, "model": settings.model_name(), "search_works": False}
    try:
        info |= index_info()
        info["search_works"] = bool(search_docs(TEST_QUERY))
    except Exception as error:  # a health check reports a broken search, it does not crash on it
        log.error("test search failed: %s", failure_place(error))
    return info


if not os.environ.get("VERCEL"):  # Vercel serves public/ itself
    app.mount("/", StaticFiles(directory=settings.PUBLIC_DIR, html=True), name="public")
