# Agent support (MCP server)

This adds a Model Context Protocol (MCP) server so local agents such as OpenCode
can use DocumentSearcher directly. It is a thin wrapper over `agent_tools.py`;
the existing GUI and CLI scripts are unchanged.

## Why this is efficient for large PDFs

The original workflow extracts and embeds an *entire* PDF, then searches the
whole collection. That is fine for a person but wasteful for an agent: a 400 MB
textbook produces hundreds of thousands of chunks, and pasting whole pages into
a tool result exhausts the model context.

The agent-facing workflow is deliberately different:

| Concern | How the MCP tools handle it |
|---|---|
| Finding relevant text | `search()` runs a **filtered** Chroma vector query (HNSW index) and returns only ~260-character snippets with source, page, and char offsets. |
| Getting more context | `read_page()` / `read_chunks()` fetch *only* the referenced page or chunk, on demand. |
| Exact terms | `grep_pdf()` uses MuPDF's fast literal search (or regex over a bounded page range) without touching the vector index. |
| Indexing huge files | `ingest_pdf()` supports `page_start`/`page_end`, batches upserts, and uses deterministic IDs so re-ingesting is idempotent. |
| Repeated page access | Extracted page text is cached under `.cache/documentsearcher/pages/`, keyed by path, mtime, size and page number. |
| Working directory | DB/cache paths are absolute and configurable, so the server works no matter where OpenCode launches it. |

Agents never call `get_all_embeddings()` (the GUI's Visualize tab), which would
load every embedding into memory.

## Tools exposed

| Tool (OpenCode Code Mode) | Purpose |
|---|---|
| `tools.documentsearcher.status()` | DB path, collection counts, indexed PDFs. |
| `tools.documentsearcher.list_pdfs(directory, recursive, limit)` | Discover PDFs and their page counts without extracting text. |
| `tools.documentsearcher.search(query, filename, page_start, page_end, n_results, ...)` | Semantic search with metadata filters; compact, citable results. |
| `tools.documentsearcher.read_chunks(chunk_ids)` | Full text for up to 20 snippet IDs. |
| `tools.documentsearcher.read_page(source, page, char_start, char_end, max_chars)` | Read one page or just a passage. `source` accepts a path or an indexed filename. |
| `tools.documentsearcher.grep_pdf(source, pattern, page_start, page_end, regex, ...)` | Exact literal/regex lookup with page numbers and short context. |
| `tools.documentsearcher.ingest_pdf(pdf_path, page_start, page_end, replace, ...)` | Index a PDF or a page range into Chroma. |

The server also supplies instructions to the agent (via MCP `instructions`)
describing the search → read/grep workflow and asking it to cite page numbers.

## Setup

Dependencies (already installed in `.venv`; declared in `requirements.txt`):

```bash
python -m pip install -r requirements.txt
```

### No machine-specific paths are committed

The checked-in `opencode.jsonc` uses a **relative** command and workspace-relative
`cwd`, so it works for anyone who clones the repo:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "documentsearcher": {
        "type": "local",
        "command": ["./.venv/bin/python", "mcp_server.py"],
        "cwd": "."
      }
    }
  }
}
```

Use `configure_agent.py` to generate the right config for your own agent and
machine. It resolves the repository location at runtime; only the generated
local file contains absolute paths, and it is not committed:

```bash
python configure_agent.py --list                  # supported agents
python configure_agent.py --agent opencode        # print config
python configure_agent.py --agent opencode --install
python configure_agent.py --agent opencode --scope global --install
python configure_agent.py --agent claude --install       # writes .mcp.json
python configure_agent.py --agent cursor --install       # writes .cursor/mcp.json
python configure_agent.py --agent generic                # prints stdio command
```

Extra PDF roots and arbitrary environment variables can be included:

```bash
python configure_agent.py --agent opencode \
  --pdf-root ~/PDFs --pdf-root ~/Research \
  --env DOCUMENTSEARCHER_LOG_LEVEL=INFO --install
```

`--install` merges into an existing config without dropping other settings
(JSONC comments are removed with a warning). Verify with `opencode mcp list`
or `/mcps`; config changes reload automatically, and `/reload` forces a full
reload. Tools appear under Code Mode as `tools.documentsearcher.*`.

On Windows the generator emits `.venv\\Scripts\\python.exe` instead of
`./.venv/bin/python`. Agents without a `cwd` option (Claude Code, Cursor,
generic stdio clients) receive absolute paths generated at setup time.

### Configuration via environment variables

| Variable | Default | Meaning |
|---|---|---|
| `DOCUMENTSEARCHER_DB` | `<repo>/chroma_db` | Chroma persistence directory. |
| `DOCUMENTSEARCHER_CACHE` | `<repo>/.cache/documentsearcher` | Page-text cache. |
| `DOCUMENTSEARCHER_PDF_ROOTS` | repo root + `~/Documents` | Colon-separated directories agents may read PDFs from. |
| `DOCUMENTSEARCHER_LOG_LEVEL` | `WARNING` | Logging level (logs go to stderr, never stdout). |

## Example agent workflow

1. `status()` → sees `words.pdf` already indexed.
2. `search("apoptosis", filename="Biology-2e_-_WEB", n_results=5)` → gets snippets with page numbers.
3. `read_page(source, page=812, char_start=1200, char_end=2800)` → reads just the relevant passage.
4. `grep_pdf(source, "apoptosis", page_start=800, page_end=820, max_results=10)` → checks exact occurrences.
5. If a PDF is not indexed: `ingest_pdf("chapter.pdf", page_start=1, page_end=60)`, then search again.

## Notes

- The GUI and `ingest_pdf.py` use pypdf and old ID format
  (`md5(basename + chunk_index)`). New MCP ingests use PyMuPDF and content-based
  IDs, so both can coexist. Use `replace=True` when re-ingesting with a
  different `chunk_size`/`overlap`, or to refresh after a PDF changes.
- Ingestion is the only mutating tool. `clear_db.py` remains a manual,
  human-controlled operation.
- The server restricts file access to `DOCUMENTSEARCHER_PDF_ROOTS`; add a
  directory to that list if your PDFs live elsewhere.
- On a fresh machine the first `search()` downloads Chroma's default embedding
  model (~80 MB) once. Progress output is suppressed so it cannot corrupt the
  MCP stdio stream; subsequent queries are fast.

## Smoke test

```bash
.venv/bin/python -c "import agent_tools; print(agent_tools.status())"
.venv/bin/python -c "import agent_tools; print(agent_tools.search('cell death', n_results=2))"
```
