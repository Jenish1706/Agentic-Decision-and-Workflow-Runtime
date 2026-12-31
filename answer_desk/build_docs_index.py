"""Builds the search index once, from one pinned documentation commit, so answers can be traced to a fixed source."""

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import httpx
import numpy as np
from fastembed import TextEmbedding

from answer_desk import settings

LINK = re.compile(r"\{% link docs/2\.0/([^ %]+?)\.md %\}")
MARKDOWN_LINK = re.compile(r"!?\[((?:[^\[\]]|\[(?:[^\[\]]|\[[^\[\]]*\])*\])*)\]\((?:\{%[^}]*%\}|[^)\s]*[/#])[^)\n]*\)")
HEADING = re.compile(r"^#{2,4} +(.*)$")


def clean_page(raw: str) -> tuple[str, str, set[str]]:
    """Return (title, body, linked_pages). Code blocks are left exactly as written."""
    front = re.match(r"---\n(.*?)\n---\n", raw, re.S)
    title = re.search(r"^title: *(.*)$", front.group(1), re.M).group(1).strip("\"' ")
    body = re.sub(r"<!--.*?-->", "", raw[front.end() :], flags=re.S)
    linked_pages = set(LINK.findall(body))
    pieces = re.split(r"(^[ \t]*```.*?^[ \t]*```[^\n]*$)", body, flags=re.S | re.M)
    for i in range(0, len(pieces), 2):  # even pieces are prose
        text = MARKDOWN_LINK.sub(r"\1", pieces[i])  # [`x`]({% link ... %}) -> `x`
        text = re.sub(r"\{%[^}]*%\}|\{:[^}]*\}", "", text)
        pieces[i] = re.sub(r"</?[a-zA-Z][^>\n]*>", " ", text)
    return title, "".join(pieces), linked_pages


def split_page(body: str, max_chars: int = 1800, min_chars: int = 200) -> list[tuple[str, str]]:
    """Split at headings, never inside a code block. Returns [(heading, text)]."""
    sections, heading, block, blocks, in_code = [], "", [], [], False

    def end_block():
        text = "\n".join(block).strip()
        if len(text) > max_chars and "```" not in text:  # a long table: cut between rows
            part = ""
            for row in text.splitlines():
                if part and len(part) + len(row) > max_chars:
                    blocks.append(part)
                    part = ""
                part = f"{part}\n{row}".strip()
            text = part
        if text:
            blocks.append(text)
        block.clear()

    def end_section():
        end_block()
        text = ""
        for part in blocks:
            if text and len(text) + len(part) > max_chars:
                sections.append((heading, text))
                text = ""
            text = f"{text}\n\n{part}".strip()
        if text:
            if len(text) < min_chars and sections and len(sections[-1][1]) + len(text) < max_chars:
                sections[-1] = (sections[-1][0], f"{sections[-1][1]}\n\n{heading}\n{text}")
            else:
                sections.append((heading, text))
        blocks.clear()

    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        found = None if in_code else HEADING.match(line)
        if found:
            end_section()
            heading = found.group(1).strip()
        elif not line.strip() and not in_code:
            end_block()
        else:
            block.append(line)
    end_section()
    return sections


def unit_rows(vectors: np.ndarray) -> np.ndarray:
    """Vectors of length 1 let a plain dot product be the similarity score."""
    return vectors / np.linalg.norm(vectors, axis=-1, keepdims=True)


def model_is_complete(folder: Path) -> bool:
    """A half downloaded model must count as missing."""
    return all((folder / name).is_file() for name in settings.EMBEDDING_FILES)


def download_embedding_model(target: Path = settings.MODEL_DIR) -> Path:
    """Fetch the pinned model files, so every machine makes the same vectors."""
    target.mkdir(parents=True, exist_ok=True)
    base = f"https://huggingface.co/{settings.EMBEDDING_REPOSITORY}/resolve/{settings.EMBEDDING_REVISION}"
    with httpx.Client(timeout=settings.DOWNLOAD_SECONDS, follow_redirects=True) as client:
        for name in settings.EMBEDDING_FILES:
            if (target / name).is_file():
                continue
            response = client.get(f"{base}/{name}")
            response.raise_for_status()
            partial_file = target / f"{name}.part"
            partial_file.write_bytes(response.content)
            partial_file.replace(target / name)
    return target


def load_embedder(folder: Path) -> TextEmbedding:
    """One thread is enough for one question and keeps memory low."""
    return TextEmbedding(settings.EMBEDDING_NAME, specific_model_path=str(folder), threads=1)


def page_name(path: str) -> str | None:
    """Return the page id of a repository path, or None when the page is not used."""
    prefix = f"{settings.DOCS_FOLDER}/"
    if not (path.startswith(prefix) and path.endswith(".md")):
        return None
    page = path[len(prefix) : -len(".md")]
    if not page.startswith(tuple(f"{part}/" for part in settings.DOCS_PARTS)):
        return None
    return None if any(word in path for word in settings.DOCS_SKIPPED) else page


def list_pages(client: httpx.Client) -> list[str]:
    """Ask the pinned commit which pages exist."""
    url = f"{settings.GITHUB_URL}/repos/{settings.DOCS_REPOSITORY}/git/trees/{settings.DOCS_COMMIT}"
    response = client.get(url, params={"recursive": "1"})
    response.raise_for_status()
    tree = response.json()
    if tree.get("truncated"):
        raise RuntimeError("GitHub returned only part of the page list")
    return sorted(page for item in tree["tree"] if (page := page_name(item["path"])))


def fetch_page(client: httpx.Client, page: str) -> str:
    """Read one raw page from the pinned commit."""
    url = f"https://raw.githubusercontent.com/{settings.DOCS_REPOSITORY}/{settings.DOCS_COMMIT}"
    response = client.get(f"{url}/{settings.DOCS_FOLDER}/{page}.md")
    response.raise_for_status()
    return response.text.replace("\r\n", "\n")


def split_pages(raw_pages: dict[str, str]) -> tuple[list[dict], dict[str, list[str]]]:
    """Turn raw pages into numbered chunks and the graph of links between them."""
    chunks, links = [], {}
    for page, raw in raw_pages.items():
        title, body, linked = clean_page(raw)
        targets = sorted((linked & raw_pages.keys()) - {page})
        if targets:
            links[page] = targets
        for number, (heading, text) in enumerate(split_page(body)):
            chunk = {"chunk_id": f"{page}#{number}", "page": page, "title": title, "heading": heading, "text": text}
            chunks.append(chunk)
    return chunks, links


def save_index(chunks: list[dict], links: dict, vectors: np.ndarray, folder: Path) -> None:
    """Write the three files the app searches, with one chunk per line so changes are readable."""
    folder.mkdir(parents=True, exist_ok=True)
    lines = ",\n".join(json.dumps(chunk, ensure_ascii=False) for chunk in chunks)
    (folder / "chunks.json").write_text(f"[\n{lines}\n]\n", encoding="utf-8", newline="\n")
    (folder / "page_links.json").write_text(json.dumps(links, indent=0) + "\n", encoding="utf-8", newline="\n")
    np.save(folder / "vectors.npy", vectors.astype(np.float16))


def build_index(folder: Path = settings.INDEX_DIR) -> dict[str, int]:
    """Download, clean, split and embed the documentation. Returns counts to compare with the plan."""
    with httpx.Client(timeout=settings.DOWNLOAD_SECONDS) as client:
        pages = list_pages(client)
        with ThreadPoolExecutor(max_workers=8) as pool:
            raw_pages = dict(zip(pages, pool.map(partial(fetch_page, client), pages), strict=True))
    chunks, links = split_pages(raw_pages)
    embedder = load_embedder(download_embedding_model())
    texts = [f"{c['title']} > {c['heading']}\n{c['text']}"[: settings.EMBEDDED_CHARS] for c in chunks]
    vectors = unit_rows(np.array(list(embedder.embed(texts, batch_size=32)), dtype=np.float32))
    save_index(chunks, links, vectors, folder)
    return {
        "pages": len(pages),
        "chunks": len(chunks),
        "longest_chunk": max(len(c["text"]) for c in chunks),
        "page_links": sum(len(targets) for targets in links.values()),
    }


def main() -> None:
    """The deploy build step only needs the model, so it can skip the documentation."""
    parser = argparse.ArgumentParser(description="Build the documentation search index.")
    parser.add_argument("--model-only", action="store_true", help="only download the embedding model")
    if parser.parse_args().model_only:
        print(f"embedding model ready in {download_embedding_model()}")
        return
    print(build_index())


if __name__ == "__main__":
    main()
