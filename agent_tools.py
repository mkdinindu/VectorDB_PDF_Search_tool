"""Agent-friendly helpers for querying large PDFs.

The GUI/CLI scripts in this repository are built around "extract everything, then
search".  That is fine for a human at a terminal but wasteful for an LLM agent:
a 400 MB textbook can contain hundreds of thousands of chunks, and stuffing pages
into a tool result quickly exhausts the model context.

This module exposes a different workflow:

1. ``search()`` runs a *filtered* vector query and returns tiny snippets with
   stable source/page/char references (Chroma's HNSW index keeps this fast).
2. ``read_page()`` / ``read_chunk()`` fetch only the exact text the agent needs.
3. ``grep_pdf()`` does literal or regex lookups on a bounded page range without
   touching the vector index at all.
4. ``ingest_pdf()`` is idempotent (deterministic IDs + upsert) and supports page
   ranges, so an agent can index just the chapter it cares about.

Paths for the DB and page-text cache are absolute (derived from this file or
environment variables), so these helpers behave the same regardless of the
current working directory of the agent host.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import re
import threading
import time
from pathlib import Path

import chromadb
import fitz  # PyMuPDF: much faster page access than pypdf
from chromadb.config import Settings

LOG = logging.getLogger("documentsearcher")

# MuPDF and the embedded Chroma client are not safe to use from several threads
# at once. MCP clients may call tools concurrently, so serialize all access.
_LOCK = threading.RLock()


def _serialized(func):
    @functools.wraps(func)
    def wrapped(*args, **kwargs):
        with _LOCK:
            return func(*args, **kwargs)
    return wrapped

REPO_ROOT = Path(__file__).resolve().parent
DB_PATH = Path(
    os.environ.get("DOCUMENTSEARCHER_DB", str(REPO_ROOT / "chroma_db"))
).expanduser().resolve()
CACHE_DIR = Path(
    os.environ.get("DOCUMENTSEARCHER_CACHE", str(REPO_ROOT / ".cache" / "documentsearcher"))
).expanduser().resolve()

DEFAULT_COLLECTION = "documents"
UPSERT_BATCH = 128
MAX_SUMMARY_CHUNKS = 200_000


# --------------------------------------------------------------------------- #
# Path handling
# --------------------------------------------------------------------------- #

def allowed_roots() -> list[Path]:
    """Directories agents may read PDFs from.

    Override with a colon-separated list in DOCUMENTSEARCHER_PDF_ROOTS.
    """
    raw = os.environ.get("DOCUMENTSEARCHER_PDF_ROOTS", "")
    if raw:
        roots = [Path(p).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip()]
    else:
        roots = [REPO_ROOT, (Path.home() / "Documents").resolve()]
    return roots


def validate_pdf_path(path: str | Path) -> Path:
    """Resolve and authorise a PDF path."""
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"PDF not found: {resolved}")
    if resolved.suffix.lower() != ".pdf":
        raise ValueError(f"Not a PDF file: {resolved}")
    roots = allowed_roots()
    if not any(resolved.is_relative_to(root) for root in roots):
        raise PermissionError(
            f"{resolved} is outside the allowed PDF roots ({', '.join(str(r) for r in roots)}). "
            "Set DOCUMENTSEARCHER_PDF_ROOTS to allow it."
        )
    return resolved


def resolve_source(value: str, collection: str = DEFAULT_COLLECTION) -> Path:
    """Accept an absolute/relative path, a bare filename, or an indexed filename."""
    candidate = Path(value).expanduser()
    looks_like_path = "/" in value or os.sep in value or candidate.suffix.lower() == ".pdf"

    if candidate.is_absolute() or (looks_like_path and candidate.exists()):
        return validate_pdf_path(candidate)

    if not looks_like_path:
        for root in allowed_roots():
            hit = root / candidate
            if hit.is_file():
                return validate_pdf_path(hit)

        # Fall back to the filename recorded in the vector index.
        try:
            found = get_client().get_collection(collection).get(
                where={"filename": value}, include=["metadatas"], limit=1
            )
            metas = found.get("metadatas") or []
            if metas and metas[0].get("source"):
                return validate_pdf_path(metas[0]["source"])
        except Exception as exc:  # missing collection, bad metadata, etc.
            LOG.debug("Filename lookup for %r failed: %s", value, exc)

    raise FileNotFoundError(
        f"Cannot resolve PDF {value!r}. Pass an absolute path or ingest it first."
    )


# --------------------------------------------------------------------------- #
# Chroma helpers
# --------------------------------------------------------------------------- #

def get_client() -> chromadb.PersistentClient:
    return chromadb.PersistentClient(
        path=str(DB_PATH), settings=Settings(anonymized_telemetry=False)
    )


def collection_names() -> list[str]:
    return sorted(c.name for c in get_client().list_collections())


def _where(
    source: str | None,
    filename: str | None,
    page_start: int | None,
    page_end: int | None,
) -> dict | None:
    clauses: list[dict] = []
    if source:
        clauses.append({"source": source})
    elif filename:
        clauses.append({"filename": filename})
    if page_start is not None:
        clauses.append({"page": {"$gte": page_start}})
    if page_end is not None:
        clauses.append({"page": {"$lte": page_end}})
    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


# --------------------------------------------------------------------------- #
# Page text (cached on disk for fast repeated access)
# --------------------------------------------------------------------------- #

def _page_text(pdf: Path, page: int, doc: fitz.Document) -> str:
    stat = pdf.stat()
    key = hashlib.sha256(
        f"{pdf}\0{stat.st_mtime_ns}\0{stat.st_size}\0{page}".encode()
    ).hexdigest()
    cache_file = CACHE_DIR / "pages" / f"{key}.txt"

    if cache_file.is_file():
        return cache_file.read_text(encoding="utf-8")

    text = doc[page - 1].get_text("text")
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_file.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, cache_file)
    return text


def _detect_printed_page(text: str) -> str | None:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    candidates = lines[:8] + lines[-8:]
    for ln in candidates:
        if re.fullmatch(r'\d{1,4}', ln):
            return ln
    for ln in candidates:
        m = re.search(r'\bPage\s+(\d{1,4})\b', ln, re.I)
        if m:
            return m.group(1)
    return None


@_serialized
def read_page(
    source: str,
    page: int,
    char_start: int | None = None,
    char_end: int | None = None,
    max_chars: int = 8000,
) -> dict:
    """Read one page on demand. `source` may be a path or an indexed filename."""
    pdf = resolve_source(source)
    max_chars = max(200, min(int(max_chars), 40_000))
    with fitz.open(pdf) as doc:
        if page < 1 or page > doc.page_count:
            raise ValueError(f"Page {page} out of range (1-{doc.page_count})")
        text = _page_text(pdf, page, doc)
        total_pages = doc.page_count

    start = max(0, int(char_start)) if char_start is not None else 0
    end = min(len(text), int(char_end)) if char_end is not None else min(len(text), start + max_chars)
    end = max(start, end)
    selected = text[start:end]
    truncated = end < len(text)
    printed_page = _detect_printed_page(text)

    return {
        "source": str(pdf),
        "page": page,
        "printed_page": printed_page,
        "printed_page_note": (
            "Detected from page text (header/footer heuristics); verify for critical citations."
            if printed_page
            else "Not detected in extracted page text; cite by PDF page index."
        ),
        "total_pages": total_pages,
        "char_start": start,
        "char_end": end,
        "chars_total": len(text),
        "text": selected,
        "truncated": truncated,
        "hint": "Use char_start/char_end to page through the rest of this text." if truncated else None,
    }


# --------------------------------------------------------------------------- #
# Ingestion
# --------------------------------------------------------------------------- #

def _chunks(text: str, chunk_size: int, overlap: int):
    start = 0
    while start < len(text):
        end = start + chunk_size
        piece = text[start:end]
        if piece.strip():
            yield start, end, piece
        start += chunk_size - overlap


@_serialized
def ingest_pdf(
    pdf_path: str,
    chunk_size: int = 500,
    overlap: int = 100,
    collection: str = DEFAULT_COLLECTION,
    page_start: int | None = None,
    page_end: int | None = None,
    replace: bool = False,
) -> dict:
    """Index a PDF (or a page range) into Chroma.

    IDs are derived from source + page + offsets + text, so re-running this is
    safe: existing chunks are updated instead of duplicated. Use `replace=True`
    to first delete all chunks from this source (needed if chunk size changed).
    """
    if chunk_size < 100 or chunk_size > 4000:
        raise ValueError("chunk_size must be between 100 and 4000")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be >= 0 and < chunk_size")

    pdf = validate_pdf_path(pdf_path)
    client = get_client()
    col = client.get_or_create_collection(name=collection)
    cache_dir = CACHE_DIR / "pages"
    cache_dir.mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    with fitz.open(pdf) as doc:
        total_pages = doc.page_count
        first = max(1, page_start or 1)
        last = min(total_pages, page_end or total_pages)
        if first > last:
            raise ValueError(f"Invalid page range {first}-{last} (document has {total_pages})")

        if replace:
            col.delete(where={"source": str(pdf)})

        ids: list[str] = []
        documents: list[str] = []
        metadatas: list[dict] = []
        pages_with_text = 0
        chunks_added = 0

        def flush() -> None:
            if not ids:
                return
            col.upsert(documents=documents, metadatas=metadatas, ids=ids)
            LOG.info("Upserted %d chunks", len(ids))
            ids.clear()
            documents.clear()
            metadatas.clear()

        for page_num in range(first, last + 1):
            text = _page_text(pdf, page_num, doc)
            if not text.strip():
                continue
            pages_with_text += 1
            for start, end, piece in _chunks(text, chunk_size, overlap):
                chunk_id = hashlib.sha1(
                    f"{pdf}\0{page_num}\0{start}\0{end}\0{piece}".encode()
                ).hexdigest()[:24]
                ids.append(chunk_id)
                documents.append(piece)
                metadatas.append({
                    "source": str(pdf),
                    "filename": pdf.stem,
                    "page": page_num,
                    "char_start": start,
                    "char_end": end,
                    "chunk": chunks_added,
                    "indexer": "fitz",
                })
                chunks_added += 1
                if len(ids) >= UPSERT_BATCH:
                    flush()
        flush()

    return {
        "source": str(pdf),
        "collection": collection,
        "pages_in_pdf": total_pages,
        "pages_scanned": last - first + 1,
        "pages_with_text": pages_with_text,
        "chunks_upserted": chunks_added,
        "chunks_in_collection": col.count(),
        "chunk_size": chunk_size,
        "overlap": overlap,
        "replace": replace,
        "seconds": round(time.monotonic() - started, 2),
        "hint": "For a different chunk_size/overlap, re-ingest with replace=True.",
    }


# --------------------------------------------------------------------------- #
# Search
# --------------------------------------------------------------------------- #

@_serialized
def search(
    query: str,
    n_results: int = 5,
    collection: str = DEFAULT_COLLECTION,
    filename: str | None = None,
    source: str | None = None,
    page_start: int | None = None,
    page_end: int | None = None,
    max_snippet_chars: int = 260,
) -> dict:
    """Semantic search with metadata filters and compact, citable snippets."""
    if not query or not query.strip():
        raise ValueError("query must not be empty")
    n_results = max(1, min(int(n_results), 20))
    max_snippet_chars = max(80, min(int(max_snippet_chars), 1000))

    client = get_client()
    if collection not in collection_names():
        return {
            "query": query,
            "collection": collection,
            "results": [],
            "message": f"Collection {collection!r} does not exist. Ingest a PDF first.",
        }
    col = client.get_collection(collection)
    total = col.count()
    if total == 0:
        return {"query": query, "collection": collection, "results": [], "message": "Collection is empty."}

    if source:
        source = str(resolve_source(source))
        filename = None

    where = _where(source, filename, page_start, page_end)
    response = col.query(
        query_texts=[query],
        n_results=min(n_results, total),
        where=where,
        include=["documents", "metadatas", "distances"],
    )

    results = []
    for chunk_id, doc, meta, distance in zip(
        response.get("ids", [[]])[0],
        response.get("documents", [[]])[0],
        response.get("metadatas", [[]])[0],
        (response.get("distances") or [[None]])[0],
    ):
        meta = meta or {}
        snippet = " ".join((doc or "").split())
        results.append({
            "chunk_id": chunk_id,
            "filename": meta.get("filename"),
            "source": meta.get("source"),
            "page": meta.get("page"),
            "char_start": meta.get("char_start"),
            "char_end": meta.get("char_end"),
            "score": round(1 - distance, 4) if distance is not None else None,
            "distance": round(distance, 4) if distance is not None else None,
            "snippet": snippet[:max_snippet_chars],
            "snippet_truncated": len(snippet) > max_snippet_chars,
        })

    return {
        "query": query,
        "collection": collection,
        "filters": where,
        "count": len(results),
        "results": results,
        "hint": "Use read_page(source, page, char_start, char_end) for the full passage.",
    }


@_serialized
def read_chunks(chunk_ids: list[str], collection: str = DEFAULT_COLLECTION) -> dict:
    """Fetch full text for chunk IDs returned by search()."""
    if not chunk_ids:
        raise ValueError("chunk_ids must not be empty")
    chunk_ids = list(dict.fromkeys(chunk_ids))[:20]
    col = get_client().get_collection(collection)
    found = col.get(ids=chunk_ids, include=["documents", "metadatas"])
    chunks = []
    for chunk_id, doc, meta in zip(
        found.get("ids") or [], found.get("documents") or [], found.get("metadatas") or []
    ):
        chunks.append({"chunk_id": chunk_id, "text": doc, "metadata": meta})
    return {"collection": collection, "requested": len(chunk_ids), "chunks": chunks}


@_serialized
def grep_pdf(
    source: str,
    pattern: str,
    page_start: int | None = None,
    page_end: int | None = None,
    max_results: int = 20,
    context_chars: int = 160,
    regex: bool = False,
) -> dict:
    """Exact literal (MuPDF fast search) or regex lookup in a bounded page range."""
    if not pattern:
        raise ValueError("pattern must not be empty")
    pdf = resolve_source(source)
    max_results = max(1, min(int(max_results), 100))
    context_chars = max(40, min(int(context_chars), 500))

    hits: list[dict] = []
    with fitz.open(pdf) as doc:
        first = max(1, page_start or 1)
        last = min(doc.page_count, page_end or doc.page_count)
        if first > last:
            raise ValueError(f"Invalid page range {first}-{last} (document has {doc.page_count})")

        for page_num in range(first, last + 1):
            page = doc[page_num - 1]
            text = _page_text(pdf, page_num, doc)

            if regex:
                for match in re.finditer(pattern, text, re.IGNORECASE):
                    hits.append({
                        "page": page_num,
                        "match": match.group(0),
                        "snippet": " ".join(text[
                            max(0, match.start() - context_chars):
                            min(len(text), match.end() + context_chars)
                        ].split()),
                    })
                    if len(hits) >= max_results:
                        break
            else:
                rectangles = page.search_for(pattern)  # MuPDF search, case-insensitive
                if rectangles:
                    index = text.lower().find(pattern.lower())
                    snippet = text[
                        max(0, index - context_chars):
                        min(len(text), index + len(pattern) + context_chars)
                    ] if index >= 0 else text[: context_chars * 2]
                    hits.append({
                        "page": page_num,
                        "count": len(rectangles),
                        "snippet": " ".join(snippet.split()),
                    })
                    if len(hits) >= max_results:
                        break

    return {
        "source": str(pdf),
        "pattern": pattern,
        "mode": "regex" if regex else "literal",
        "pages_scanned": last - first + 1,
        "pages_scanned_from": first,
        "pages_scanned_to": last,
        "hits": hits,
        "hit_count": len(hits),
        "truncated": len(hits) >= max_results,
        "hint": "Narrow page_start/page_end for very large PDFs.",
    }


# --------------------------------------------------------------------------- #
# Discovery / status
# --------------------------------------------------------------------------- #

@_serialized
def status(include_sources: bool = True) -> dict:
    """Report DB location, collections, and indexed PDFs."""
    collections = []
    client = get_client()
    for col in client.list_collections():
        count = col.count()
        entry: dict = {"name": col.name, "chunks": count}
        if include_sources and count and count <= MAX_SUMMARY_CHUNKS:
            metas = col.get(include=["metadatas"], limit=MAX_SUMMARY_CHUNKS).get("metadatas") or []
            by_source: dict[str, dict] = {}
            for meta in metas:
                source = meta.get("source", "unknown")
                item = by_source.setdefault(source, {"chunks": 0, "pages": set(), "filename": meta.get("filename")})
                item["chunks"] += 1
                if meta.get("page") is not None:
                    item["pages"].add(meta["page"])
            entry["sources"] = [
                {
                    "source": source,
                    "filename": item["filename"],
                    "chunks": item["chunks"],
                    "min_page": min(item["pages"]) if item["pages"] else None,
                    "max_page": max(item["pages"]) if item["pages"] else None,
                }
                for source, item in sorted(
                    by_source.items(), key=lambda pair: pair[1]["chunks"], reverse=True
                )[:20]
            ]
        collections.append(entry)

    return {
        "db_path": str(DB_PATH),
        "cache_dir": str(CACHE_DIR),
        "allowed_roots": [str(root) for root in allowed_roots()],
        "collections": collections,
    }


@_serialized
def list_pdfs(directory: str | None = None, recursive: bool = False, limit: int = 100) -> dict:
    """List PDFs with page counts, without extracting their text."""
    root = Path(directory).expanduser().resolve() if directory else REPO_ROOT
    if not root.is_dir():
        raise NotADirectoryError(f"Not a directory: {root}")
    if not any(root.is_relative_to(allowed) for allowed in allowed_roots()):
        raise PermissionError(f"Directory outside allowed PDF roots: {root}")

    limit = max(1, min(int(limit), 500))
    iterator = root.rglob("*.pdf") if recursive else root.glob("*.pdf")
    skip = {".venv", ".cache", ".git", "chroma_db", "__pycache__"}
    files = []
    for path in sorted(iterator):
        if len(files) >= limit:
            break
        if any(part in skip or part.startswith(".") for part in path.relative_to(root).parts[:-1]):
            continue
        try:
            stat = path.stat()
            with fitz.open(path) as doc:
                pages = doc.page_count
            files.append({
                "source": str(path),
                "filename": path.stem,
                "pages": pages,
                "size_bytes": stat.st_size,
            })
        except Exception as exc:
            LOG.warning("Could not inspect %s: %s", path, exc)

    return {"directory": str(root), "recursive": recursive, "pdfs": files, "count": len(files)}
