"""Offers the same search tool over MCP, so a person writing a reply can use it from another app."""

from dataclasses import asdict

from mcp.server.mcpserver import MCPServer

from answer_desk.search_docs import search_docs

server = MCPServer("docs-answer-desk")


@server.tool()
def search_duckdb_docs(query: str) -> list[dict[str, str]]:
    """Search the DuckDB 2.0 documentation. Returns 8 excerpts with page, heading, link and text."""
    return [asdict(hit) for hit in search_docs(query)]


if __name__ == "__main__":
    server.run("stdio")
