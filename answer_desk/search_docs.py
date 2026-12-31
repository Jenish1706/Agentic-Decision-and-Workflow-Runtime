"""The only tool the agent has: find documentation excerpts by meaning, helped by the pages' own links."""

import json
import tempfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np

from answer_desk import settings
from answer_desk.build_docs_index import download_embedding_model, load_embedder, model_is_complete, unit_rows


@dataclass(frozen=True)
class Hit:
    """One excerpt, with everything a person needs to check it at the source."""

    chunk_id: str
    page: str
    title: str
    heading: str
    url: str
    text: str


@dataclass(frozen=True)
class Index:
    """The loaded index files."""

    chunks: list[dict]
    links: dict[str, list[str]]
    vectors: np.ndarray
    page_of: list[str]
    chunks_of: dict[str, list[int]]


@cache
def load_index(folder: Path = settings.INDEX_DIR) -> Index:
    """Read the index once per process."""
    chunks = json.loads((folder / "chunks.json").read_text(encoding="utf-8"))
    links = json.loads((folder / "page_links.json").read_text(encoding="utf-8"))
    vectors = np.load(folder / "vectors.npy").astype(np.float32)
    if len(vectors) != len(chunks):
        raise RuntimeError("chunks.json and vectors.npy do not match, build the index again")
    page_of = [chunk["page"] for chunk in chunks]
    chunks_of: dict[str, list[int]] = {}
    for position, page in enumerate(page_of):
        chunks_of.setdefault(page, []).append(position)
    return Index(chunks, links, vectors, page_of, chunks_of)


@cache
def embedder():
    """Use the files from the build step, or fetch them to the temporary folder if a deploy lost them."""
    folder = settings.MODEL_DIR
    if not model_is_complete(folder):
        folder = download_embedding_model(Path(tempfile.gettempdir()) / "embedding_model")
    return load_embedder(folder)


def embed_question(text: str) -> np.ndarray:
    """Turn a question into a unit vector."""
    return unit_rows(np.asarray(next(iter(embedder().query_embed(text))), dtype=np.float32))


def rank_pages(chunk_ranking, page_of, links, weight: float = 0.25) -> list[str]:
    """Turn a chunk ranking into a page ranking, then lift pages that the top three pages link to."""
    pages = list(dict.fromkeys(page_of[c] for c in chunk_ranking))[:12]
    score = {page: 1 / (3 + i) for i, page in enumerate(pages)}
    for i, page in enumerate(pages[:3]):
        for target in links.get(page, ()):
            score[target] = score.get(target, 0) + weight / (3 + i) / len(links[page]) ** 0.5
    return sorted(score, key=score.get, reverse=True)


def pages_for_scores(index: Index, scores: np.ndarray) -> list[str]:
    """Rank pages from chunk scores, leaving out linked pages that have no text in the index."""
    best = np.argsort(-scores, kind="stable")[: settings.CHUNKS_SEARCHED].tolist()
    return [page for page in rank_pages(best, index.page_of, index.links) if page in index.chunks_of]


def find_pages(query: str) -> list[str]:
    """Return pages in the order search uses them, so search quality can be measured."""
    index = load_index()
    return pages_for_scores(index, index.vectors @ embed_question(query))


def search_docs(query: str) -> list[Hit]:
    """Return 8 excerpts: two from each of the best three pages and one from each of the next two."""
    index = load_index()
    scores = index.vectors @ embed_question(query)
    hits = []
    for page, take in zip(pages_for_scores(index, scores), settings.CHUNKS_PER_PAGE, strict=False):
        for position in sorted(index.chunks_of[page], key=lambda i: -scores[i])[:take]:
            chunk = index.chunks[position]
            hits.append(Hit(url=f"{settings.DOCS_URL}{page}", **chunk))
    return hits


def index_info() -> dict[str, str | int]:
    """Which documentation is loaded, for the health check and saved drafts."""
    return {"index_version": settings.DOCS_COMMIT, "chunks": len(load_index().chunks)}
