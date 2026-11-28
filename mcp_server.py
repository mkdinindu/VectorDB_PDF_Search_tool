#!/usr/bin/env python3
"""MCP server that lets local agents (OpenCode, Claude Code, etc.) query PDFs.

Stdio transport, read-only by default except for the explicit `ingest_pdf`
tool. Start it directly with:

    .venv/bin/python mcp_server.py

Or register it with OpenCode (see AGENT_SUPPORT.md).
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from contextlib import contextmanager

LOG = logging.getLogger("documentsearcher")


@contextmanager
def _silence_stdout():
    """Keep library chatter off the MCP stdio JSON stream."""
    saved = os.dup(1)
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(null)
        os.close(saved)


# Chroma downloads its embedding model on first query; progress bars must not
# end up on the MCP stdio JSON stream.
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TQDM_DISABLE", "1")

with _silence_stdout():
    from mcp.server.mcpserver import MCPServer  # noqa: E402
    import agent_tools as tools  # noqa: E402

logging.basicConfig(
    level=os.environ.get("DOCUMENTSEARCHER_LOG_LEVEL", "WARNING").upper(),
    stream=sys.stderr,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

INSTRUCTIONS = """\
Local semantic PDF search over a persistent Chroma index.

Recommended workflow for large PDFs:
1. Call status() to see which PDFs are already indexed.
2. Call search(query, filename=..., page_start=..., page_end=...) to find small,
   citable snippets. Metadata filters make this fast and avoid unrelated hits.
3. Call read_page(source, page, char_start, char_end) for the full passage, or
   read_chunks(chunk_ids) when a snippet is enough.
4. If you need an exact term, call grep_pdf(source, pattern, page_start,
   page_end) instead of reading the whole PDF.

Do NOT try to read an entire large PDF into context. Ingest a PDF (or just a
page range) with ingest_pdf before searching it. Results include source paths
and 1-based page numbers; always cite them in answers.\
"""

server = MCPServer(
    name="documentsearcher",
    instructions=INSTRUCTIONS,
)


@server.tool()
def status(include_sources: bool = True) -> dict:
    """Show DB path, collections, chunk counts, and indexed PDFs."""
    return tools.status(include_sources=include_sources)


@server.tool()
def list_pdfs(directory: str | None = None, recursive: bool = False, limit: int = 100) -> dict:
    """List available PDFs with page counts. Does not extract text."""
    return tools.list_pdfs(directory=directory, recursive=recursive, limit=limit)


@server.tool()
def ingest_pdf(
    pdf_path: str,
    chunk_size: int = 500,
    overlap: int = 100,
    collection: str = "documents",
    page_start: int | None = None,
    page_end: int | None = None,
    replace: bool = False,
) -> dict:
    """Index a PDF or a 1-based page range into Chroma for semantic search.

    Safe to re-run: chunk IDs are deterministic and are upserted. Use
    replace=True when changing chunk_size/overlap. For a huge PDF, index only
    the pages you need. Returns chunk counts and elapsed time.
    """
    return tools.ingest_pdf(
        pdf_path=pdf_path,
        chunk_size=chunk_size,
        overlap=overlap,
        collection=collection,
        page_start=page_start,
        page_end=page_end,
        replace=replace,
    )


@server.tool()
def search(
    query: str,
    n_results: int = 5,
    collection: str = "documents",
    filename: str | None = None,
    source: str | None = None,
    page_start: int | None = None,
    page_end: int | None = None,
    max_snippet_chars: int = 260,
) -> dict:
    """Semantic search returning short snippets with source, page, and score.

    Use filename/source and page_start/page_end to narrow the search inside a
    large PDF. Each result contains a chunk_id for read_chunks().
    """
    return tools.search(
        query=query,
        n_results=n_results,
        collection=collection,
        filename=filename,
        source=source,
        page_start=page_start,
        page_end=page_end,
        max_snippet_chars=max_snippet_chars,
    )


@server.tool()
def read_chunks(chunk_ids: list[str], collection: str = "documents") -> dict:
    """Fetch full text for up to 20 chunk IDs returned by search()."""
    return tools.read_chunks(chunk_ids=chunk_ids, collection=collection)


@server.tool()
def read_page(
    source: str,
    page: int,
    char_start: int | None = None,
    char_end: int | None = None,
    max_chars: int = 8000,
) -> dict:
    """Read one page on demand; source may be a path or an indexed filename.

    Returns PDF page index and attempts to detect a printed page number from
    header/footer text (printed_page). Use char_start/char_end for a passage.
    Text is capped at max_chars (default 8000).
    """
    return tools.read_page(
        source=source,
        page=page,
        char_start=char_start,
        char_end=char_end,
        max_chars=max_chars,
    )


@server.tool()
def grep_pdf(
    source: str,
    pattern: str,
    page_start: int | None = None,
    page_end: int | None = None,
    max_results: int = 20,
    context_chars: int = 160,
    regex: bool = False,
) -> dict:
    """Find an exact literal (fast MuPDF search) or regex in a page range.

    Returns at most max_results hits with short context snippets and page
    numbers. Use this for exact terms, names, or numbers that vector search
    may miss.
    """
    return tools.grep_pdf(
        source=source,
        pattern=pattern,
        page_start=page_start,
        page_end=page_end,
        max_results=max_results,
        context_chars=context_chars,
        regex=regex,
    )


async def main() -> None:
    await server.run_stdio_async()


if __name__ == "__main__":
    asyncio.run(main())
