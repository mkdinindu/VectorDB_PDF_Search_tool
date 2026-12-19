# DocumentSearcher

Local semantic PDF search (ChromaDB) with a tkinter GUI, CLI scripts, and an
MCP server so coding agents can query large PDFs efficiently.

## Quick start

```bash
git clone <repo-url>
cd DocumentSearcher

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

On Windows use `.venv\Scripts\python.exe` instead of `.venv/bin/python`.

## Use it from an AI agent

### OpenCode

The repo's `opencode.jsonc` registers the server with a relative command, so no
editing is needed. Start OpenCode in this directory and check:

```bash
opencode mcp list
```

Tools are available under Code Mode as `tools.documentsearcher.*`.

### Any other agent

Generate the config for your client:

```bash
.venv/bin/python configure_agent.py --list
.venv/bin/python configure_agent.py --agent claude --install      # .mcp.json
.venv/bin/python configure_agent.py --agent cursor --install      # .cursor/mcp.json
.venv/bin/python configure_agent.py --agent generic               # prints stdio command
.venv/bin/python configure_agent.py --agent opencode --scope global --install
```

Add PDF directories outside the repo with `--pdf-root ~/PDFs` (repeatable).
Generated global/third-party configs are machine-local; the repository itself
contains no absolute paths.

### Recommended agent workflow

1. `status()` — see which PDFs are already indexed.
2. `search(query, filename=..., page_start=..., page_end=...)` — get small snippets with page numbers.
3. `read_page(source, page, char_start, char_end)` — fetch only the relevant passage.
4. `grep_pdf(source, pattern, page_start, page_end)` — exact term lookup.
5. For a new PDF: `ingest_pdf("chapter.pdf", page_start=1, page_end=60)` — index a range, not the whole book.

The first `search()` downloads Chroma's embedding model (~80 MB) once. The DB
lives in `chroma_db/` and page text is cached in `.cache/documentsearcher/`.

## GUI / CLI

```bash
.venv/bin/python gui.py                     # Search / Ingest / Alternatives / Visualize
.venv/bin/python ingest_pdf.py ch01.pdf     # index a PDF
.venv/bin/python pinpoint.py "query"        # search with page numbers
```

See [AGENT_SUPPORT.md](AGENT_SUPPORT.md) for the full tool reference and configuration details.
