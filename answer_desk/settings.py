"""Paths, limits and model addresses live here, so no other file holds a magic number."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX_DIR = ROOT / "docs_index"
MODEL_DIR = ROOT / "embedding_model"
EVALUATION_DIR = ROOT / "evaluation"
RESULTS_FILE = EVALUATION_DIR / "results.json"
PUBLIC_DIR = ROOT / "public"
DATABASE_FILE = ROOT / "data" / "review_desk.sqlite"

DOCS_REPOSITORY = "duckdb/duckdb-web"
DOCS_COMMIT = "97f371fe6835efdd22d58b182de65fc694fd53ce"
DOCS_FOLDER = "docs/2.0"
DOCS_PARTS = (
    "sql",
    "guides",
    "data",
    "configuration",
    "connect",
    "operations_manual",
    "core_extensions",
    "clients/python",
    "clients/cli",
)
DOCS_SKIPPED = ("reference", "/api/")
DOCS_URL = "https://duckdb.org/docs/2.0/"
DOWNLOAD_SECONDS = 60

EMBEDDING_NAME = "BAAI/bge-small-en-v1.5"
EMBEDDING_REPOSITORY = "Qdrant/bge-small-en-v1.5-onnx-Q"
EMBEDDING_REVISION = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
EMBEDDING_FILES = (
    "config.json",
    "model_optimized.onnx",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
)
EMBEDDED_CHARS = 2000

CHUNKS_SEARCHED = 60
CHUNKS_PER_PAGE = (2, 2, 2, 1, 1)  # pages 1 to 3 give two excerpts, pages 4 and 5 give one

MAX_CALLS = 5
QUOTE_MIN_CHARS = 20

OLLAMA_URL = "http://127.0.0.1:11434/v1"
OLLAMA_MODEL = "qwen2.5:7b-instruct"
OLLAMA_SECONDS = 120
OLLAMA_MAX_TOKENS = 1200
OLLAMA_SEED = 7
GATEWAY_URL = "https://ai-gateway.vercel.sh/v1"
DEFAULT_GATEWAY_MODEL = "alibaba/qwen4-35b-a3b"
GATEWAY_SECONDS = 45
GATEWAY_MAX_TOKENS = 4000
MAX_RETRY_WAIT_SECONDS = 10
PRICES_PER_MILLION = {  # US dollars for input and output tokens
    "alibaba/qwen4-35b-a3b": (0.06, 0.36),
    "openai/gpt-5.4-nano": (0.20, 1.25),
    "anthropic/claude-haiku-5.5": (0.10, 0.50),
}

QUESTION_MIN_CHARS = 5
QUESTION_MAX_CHARS = 1000
MAX_AT_ONCE = 5

SIMILAR_REPLY_SCORE = 0.76
SIMILAR_REPLY_LIMIT = 2
SENDING_TIMEOUT_SECONDS = 120
GITHUB_URL = "https://api.github.com"
GITHUB_SECONDS = 20


def model_host() -> str:
    """The deployed app has no local model, so it uses the gateway unless told otherwise."""
    return os.environ.get("MODEL_HOST") or ("gateway" if os.environ.get("VERCEL") else "ollama")


def model_name() -> str:
    """One place decides which model answers, so reports and requests always agree."""
    if model_host() == "gateway":
        return os.environ.get("GATEWAY_MODEL") or DEFAULT_GATEWAY_MODEL
    return OLLAMA_MODEL


def demo_repository() -> str:
    """The only repository that may ever receive a reply."""
    return os.environ.get("DEMO_REPOSITORY", "").strip()
