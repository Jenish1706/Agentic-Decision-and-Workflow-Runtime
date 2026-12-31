"""Search must return the planned excerpts, follow page links, and give the same result over MCP."""

import asyncio
from dataclasses import asdict

from mcp import Client

from answer_desk.docs_mcp_server import server
from answer_desk.search_docs import find_pages, load_index, rank_pages, search_docs

QUESTION = "ON CONFLICT DO UPDATE SET excluded"


def test_search_returns_eight_excerpts_in_page_order():
    hits = search_docs(QUESTION)
    pages = list(dict.fromkeys(hit.page for hit in hits))
    assert pages == find_pages(QUESTION)[:5]
    assert [sum(hit.page == page for hit in hits) for page in pages] == [2, 2, 2, 1, 1]
    assert "sql/statements/insert" in pages
    assert all(hit.url == f"https://duckdb.org/docs/2.0/{hit.page}" and hit.text for hit in hits)


def test_a_linked_page_is_lifted_above_an_unlinked_one():
    page_of = ["a", "b", "c", "d", "e"]
    ranked = rank_pages(range(5), page_of, {"a": ["e"]})
    assert ranked.index("e") < ranked.index("c")
    assert rank_pages(range(5), page_of, {}) == page_of


def test_every_linked_page_that_search_returns_has_text():
    index = load_index()
    assert all(page in index.chunks_of for page in find_pages("copy a database to another file"))


def test_mcp_tool_returns_the_same_hits_as_the_function():
    async def call() -> dict:
        async with Client(server) as client:
            tools = (await client.list_tools()).tools
            assert [tool.name for tool in tools] == ["search_duckdb_docs"]
            result = await client.call_tool("search_duckdb_docs", {"query": QUESTION})
            return result.structured_content

    assert asyncio.run(call())["result"] == [asdict(hit) for hit in search_docs(QUESTION)]
