"""A scripted fake model and fixed excerpts, so the real loop runs in tests without any model."""

import json

import httpx

from answer_desk.answer_agent import Claim, Step
from answer_desk.search_docs import Hit

COPY_TEXT = (
    "The `COPY` statement moves data between DuckDB and files.\n"
    "Use `COPY tbl TO 'out.parquet' (FORMAT parquet)` to write a table to a Parquet file.\n"
    "The `memory_limit` setting caps how much memory DuckDB may use."
)
CSV_TEXT = (
    "The `read_csv` function reads CSV files. Set **ignore_errors** to skip rows that cannot be parsed.\n"
    "Read a remote file with `read_csv('https://example.org/flights.csv')` after loading httpfs."
)


def hit(name: str, text: str) -> Hit:
    return Hit(f"{name}#0", name, name.title(), "Overview", f"https://duckdb.org/docs/2.0/{name}", text)


HITS = [hit("copy", COPY_TEXT), hit("csv", CSV_TEXT)]
GOOD_QUOTE = "moves data between DuckDB and files"


def checked_sleep(seconds: float) -> None:
    """Fail the way the real sleep does, without waiting."""
    if not seconds >= 0:
        raise ValueError("sleep length must be non-negative")


def fixed_search(query: str) -> list[Hit]:
    return list(HITS)


def claim(text: str = "COPY moves data to files.", excerpt: int = 1, quote: str = GOOD_QUOTE) -> Claim:
    return Claim(text=text, excerpt=excerpt, quote=quote)


def step(action: str, query: str = "", claims: list | None = None, sql: str = "", reason: str = "") -> Step:
    return Step(action=action, query=query, claims=claims or [], sql=sql, reason=reason)


def answer(*claims: Claim, sql: str = "") -> Step:
    return step("answer", claims=list(claims or [claim()]), sql=sql)


class FakeModel:
    """Returns the scripted steps one by one and remembers what it was sent."""

    def __init__(self, *script):
        self.script = list(script)
        self.seen: list[list[dict]] = []

    def __call__(self, messages: list[dict]) -> Step:
        self.seen.append([dict(message) for message in messages])
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def chat_reply(content: str | dict, finish: str = "stop", status: int = 200) -> httpx.Response:
    """What a model server sends back."""
    text = content if isinstance(content, str) else json.dumps(content)
    payload = {
        "choices": [{"finish_reason": finish, "message": {"content": text}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10},
    }
    return httpx.Response(status, json=payload, headers={"Retry-After": "0"})
