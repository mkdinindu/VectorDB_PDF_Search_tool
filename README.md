# DocumentSearcher

Local semantic PDF search powered by a persistent [ChromaDB](https://www.trychroma.com/) vector index. Search large PDFs by *meaning*, jump straight to the source page, and expose the same capability to AI coding agents through a Model Context Protocol (MCP) server.

Everything runs locally — no API keys, no cloud services, and no uploads of your documents.

<img width="1316" height="805" alt="Screenshot from 2026-12-19 19-58-39" src="https://github.com/user-attachments/assets/e075442a-4d7f-4e74-8eba-366d7896c7a0" />
<img width="1316" height="805" alt="Screenshot from 2026-12-19 19-59-12" src="https://github.com/user-attachments/assets/79b7cc39-e233-49b8-9948-03260e168860" />




## Features

- **Semantic search** — embed PDF text into ChromaDB and retrieve the most relevant chunks with similarity scores.
- **Page-level citations** — every chunk records its source file, page number, and character offsets, so answers can be traced back to the PDF.
- **Desktop GUI (tkinter)** with four tabs:
  - *Search* — query the index, browse ranked snippets, and double-click a result to open the PDF at that page.
  - *Ingest PDF* — add a PDF with configurable chunk size and overlap.
  - *Find Alternatives* — discover how a technical concept is worded elsewhere in the documents (exact vs. alternative matches).
  - *Visualize* — project embeddings into 2D with PCA and explore clusters.
- **CLI scripts** for ingestion, querying, pinpointing pages, and database maintenance.
- **MCP server** for AI agents (OpenCode, Claude Code, Cursor, or any stdio MCP client) with a compact, context-efficient `search → read` workflow, page-range ingestion, exact-text grep, and disk-cached page text.
- **Token-efficiency tooling** that compares normal "read whole pages" handling with the targeted DocumentSearcher approach.

## Requirements

- Python 3.10 or newer (the MCP code uses modern type-hint syntax)
- A desktop environment with Tkinter for the GUI (usually bundled with CPython)
- Dependencies listed in `requirements.txt`: `chromadb`, `mcp`, `pypdf`, `PyMuPDF`, `Pillow`, `matplotlib`, `numpy`, and `scikit-learn`

> **Note:** scanned/image-only PDFs contain no extractable text. Run OCR on them before ingestion.

## Installation

```bash
git clone https://github.com/mkdinindu/VectorDB_PDF_Search_tool.git
cd VectorDB_PDF_Search_tool

python3 -m venv .venv
# Linux / macOS
.venv/bin/python -m pip install -r requirements.txt
# Windows
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The first embedding query downloads Chroma's default embedding model (~80 MB) once; later queries are fast and offline.

PDFs, the vector database (`chroma_db/`), and page caches (`.cache/`) are intentionally excluded by `.gitignore`, so add your own PDFs to the working directory before indexing.

## Usage

### Desktop GUI

```bash
.venv/bin/python gui.py
```

### Command line

```bash
# Index a PDF (chunk size and overlap are optional; defaults: 500 / 100)
.venv/bin/python ingest_pdf.py my_document.pdf --chunk-size 500 --overlap 100

# Semantic search — ranked snippets with scores
.venv/bin/python query.py "what is apoptosis" --n-results 5

# Search and pinpoint exact source pages (--open launches the PDF viewer on Linux)
.venv/bin/python pinpoint.py "cell death" --open

# Delete a collection, or delete the whole database with --hard
.venv/bin/python clear_db.py
.venv/bin/python clear_db.py --hard
```

All CLI tools default to the `documents` collection; use `--collection <name>` to work with another one.

### MCP server for AI agents

The repo's `opencode.jsonc` already registers the server with relative paths, so starting OpenCode in this directory is enough:

```bash
opencode mcp list
```

Tools are available under Code Mode as `tools.documentsearcher.*`. For other clients, generate a config with `configure_agent.py`:

```bash
.venv/bin/python configure_agent.py --list
.venv/bin/python configure_agent.py --agent claude --install       # .mcp.json
.venv/bin/python configure_agent.py --agent cursor --install       # .cursor/mcp.json
.venv/bin/python configure_agent.py --agent opencode --scope global --install
.venv/bin/python configure_agent.py --agent generic                # print stdio command
```

Use `--pdf-root ~/PDFs` (repeatable) to allow access to PDFs outside the repo. Start the server manually with `.venv/bin/python mcp_server.py`.

#### Exposed tools

| Tool | Purpose |
|---|---|
| `status()` | DB path, collections, chunk counts, and indexed PDFs |
| `list_pdfs(directory, recursive, limit)` | Discover PDFs and page counts without extracting text |
| `ingest_pdf(pdf_path, page_start, page_end, replace, ...)` | Index a whole PDF or just a page range; re-runs are idempotent |
| `search(query, filename, source, page_start, page_end, n_results, ...)` | Filtered semantic search returning short, citable snippets |
| `read_chunks(chunk_ids)` | Fetch full text for up to 20 result chunks |
| `read_page(source, page, char_start, char_end, max_chars)` | Read one page or a specific passage on demand |
| `grep_pdf(source, pattern, page_start, page_end, regex, ...)` | Fast exact-term or regex lookup with page numbers |

**Recommended agent workflow**

1. `status()` — see what is already indexed.
2. `search("query", filename="...", page_start=1, page_end=60)` — find relevant snippets.
3. `read_page(...)` or `read_chunks(...)` — fetch only the needed context.
4. `grep_pdf(...)` — verify exact terms, names, or numbers.
5. For a new document: `ingest_pdf("chapter.pdf", page_start=1, page_end=60)`.

This avoids loading an entire 400 MB textbook into the model's context. See [AGENT_SUPPORT.md](AGENT_SUPPORT.md) for the full reference.

#### Configuration via environment variables

| Variable | Default | Meaning |
|---|---|---|
| `DOCUMENTSEARCHER_DB` | `<repo>/chroma_db` | Chroma persistence directory |
| `DOCUMENTSEARCHER_CACHE` | `<repo>/.cache/documentsearcher` | Page-text cache directory |
| `DOCUMENTSEARCHER_PDF_ROOTS` | repo root + `~/Documents` | Allowed PDF directories (path-list separator: `:` on Unix, `;` on Windows) |
| `DOCUMENTSEARCHER_LOG_LEVEL` | `WARNING` | Log level; logs always go to stderr so the MCP stdio stream stays clean |

## Project structure

| File | Description |
|---|---|
| `gui.py` | Tkinter application (search, ingestion, alternatives, visualization) |
| `functions.py` | Shared ingestion/chunking/query helpers used by the GUI |
| `ingest_pdf.py`, `query.py`, `pinpoint.py`, `clear_db.py` | CLI utilities |
| `agent_tools.py` | Core agent-facing logic: cached page access, ingestion, search, grep |
| `mcp_server.py` | MCP stdio server exposing that logic as tools |
| `configure_agent.py` | Generates MCP client configuration for various agents |
| `opencode.jsonc` | Portable OpenCode MCP registration |
| `chroma_db/`, `.cache/` | Generated, git-ignored database and cache |

## How it works

1. Text is extracted page by page (`pypdf` for the GUI/CLI, PyMuPDF for the agent path) and split into overlapping character chunks (default 500 characters, 100-character overlap).
2. ChromaDB embeds each chunk and stores deterministic IDs plus metadata (`source`, `page`, `char_start`, `char_end`, `chunk`, `filename`).
3. Queries run a vector search; results are ranked by distance (shown as `score = 1 - distance`) and linked back to the source page.
4. The agent tools add metadata filtering, batched/upsert ingestion, on-disk page caching, and exact-text search for precise follow-up lookups.

The GUI and CLI use one ID scheme and the MCP ingestion uses another (content-based IDs), so both workflows can coexist in the same collection. Use `replace=True` in `ingest_pdf()` when changing chunk settings or after a PDF is updated.

## License

MIT
