"""core/ingest.py - idempotent ingestion: load -> chunk -> embed -> upsert (incremental by content hash).

Purpose
    Documents are Markdown files whose YAML front matter carries identity and access control:

        ---
        doc_id: "hr-002"
        title: "Parental Leave Policy"
        department: "hr"
        tenant: "acme"
        allowed_groups: ["all-staff"]
        sensitivity: 0          # 0 public, 1 internal, 2 confidential, 3 restricted
        source: "confluence"
        ---
        # Parental Leave Policy
        ...

    Unchanged documents are skipped (same doc_hash already stored); a changed document is deleted and
    re-inserted, so stale chunks of an edited document never survive. The same command can therefore run on
    every start and in every CI build.

    Permissions are part of the chunk metadata. Keeping them current is the hard operational problem of
    enterprise RAG: K1 resolves the USER's groups live (from the token, at query time) and stores the
    DOCUMENT's groups on its chunks; urgent removals (legal holds) go to data/revoked_docs.json, which is
    checked at query time without re-indexing (k1/acl.py).

Outcome
    load_corpus(Path("data/corpus")) -> [Document(doc_id, text, metadata), ...]
    ingest(docs, "kb", force=False)  -> {"docs": 27, "indexed": 27, "skipped": 0, "chunks": 39, "removed": 0}
                                        (second run: "indexed": 0, "skipped": 27 - unchanged documents are not re-embedded)

Used by
    core/bootstrap.py (start-up / repair), agent_api/routes.py (admin ingest), scripts/ingest_knowledge.py,
    scripts/chunking_experiment.py, tests.

Uses
    core/chunking.py, core/embeddings.py, core/vectorstore (get_store), core/config.py, PyYAML.
"""
from __future__ import annotations  # postponed annotations

import hashlib  # content hash per document
import json  # make front-matter values JSON-safe (dates -> strings)
import logging  # progress lines in logs/agent.log
from dataclasses import dataclass  # the Document container
from pathlib import Path  # file paths
from typing import Any, Iterable  # type hints

import yaml  # front matter parser

from .chunking import chunk_document  # strategies
from .config import get_settings  # chunking settings
from .embeddings import get_embeddings  # embedding model
from .vectorstore import Record, get_store  # storage

# used here by ingest
log = logging.getLogger(__name__)  # logger "core.ingest"


# used here by ingest, load_corpus, parse_markdown
@dataclass
class Document:  # one markdown document: its id, text and front-matter metadata (ACL fields included)
    """One source document with its metadata (identity + ACL)."""

    doc_id: str  # stable id, e.g. "fin-004"
    text: str  # markdown body without the front matter
    metadata: dict[str, Any]  # title, department, tenant, allowed_groups, sensitivity, source, ...


def parse_markdown(path: Path) -> Document:  # used here by load_corpus; tested in test_platform.py
    """Read one Markdown file with optional YAML front matter."""
    raw = path.read_text(encoding="utf-8")  # whole file
    meta: dict[str, Any] = {}  # no front matter yet
    body = raw  # body = everything when there is no front matter
    if raw.startswith("---"):  # front matter block at the top
        _, fm, body = raw.split("---", 2)  # "", front matter, body
        meta = yaml.safe_load(fm) or {}  # parse YAML (safe_load never runs code)
        meta = json.loads(json.dumps(meta, default=str))  # dates and other types -> JSON-safe values
    meta.setdefault("doc_id", path.stem)  # file name as id when missing
    meta.setdefault("title", path.stem.replace("-", " ").title())  # readable title when missing
    meta.setdefault("tenant", "acme")  # documents without a tenant belong to the default tenant
    # missing ACL labels fail CLOSED: no groups = nobody, no sensitivity = restricted (k1/acl.py does the same)
    meta.setdefault("allowed_groups", [])  # nobody
    meta.setdefault("sensitivity", 3)  # most restrictive
    return Document(str(meta["doc_id"]), body.strip(), meta)  # ready to chunk


# used by core/bootstrap.py (ingest); scripts/chunking_experiment.py (_sweep); tested in test_platform.py
def load_corpus(root: Path) -> list[Document]:
    """Every *.md file below root, in a stable order (README.md files are skipped)."""
    # every .md under root except README.md, in a stable order
    return [parse_markdown(p) for p in sorted(Path(root).rglob("*.md")) if p.name.lower() != "readme.md"]


# used by core/bootstrap.py (ingest); scripts/chunking_experiment.py (_sweep); tested in test_platform.py
def ingest(docs: Iterable[Document], collection: str = "kb", *, strategy: str | None = None, size: int | None = None,
           # overlap/force: chunk overlap in words; force=True re-embeds documents even when unchanged
           overlap: int | None = None, force: bool = False) -> dict[str, int]:
    """Chunk, embed and store documents; unchanged documents are skipped unless force=True."""
    s = get_settings()  # chunking settings
    store = get_store(collection)  # JSON file or MongoDB collection
    emb = get_embeddings()  # embedding model
    if hasattr(store, "ensure_indexes"):  # MongoDB: filter-field indexes (+ the Atlas vector index)
        store.ensure_indexes()  # idempotent
    stats = {"docs": 0, "indexed": 0, "skipped": 0, "chunks": 0}  # docs = in the corpus; indexed = (re)embedded
    seen: set[str] = set()  # doc ids in this corpus
    for doc in docs:  # each document
        stats["docs"] += 1  # count
        seen.add(doc.doc_id)  # remember
        # content hash (text + metadata): an edited document or changed ACL gets a new hash and is re-indexed
        doc_hash = hashlib.sha256((doc.text + json.dumps(doc.metadata, sort_keys=True)).encode()).hexdigest()[:16]
        if not force and store.count({"doc_id": doc.doc_id, "doc_hash": doc_hash}) > 0:  # stored and unchanged
            stats["skipped"] += 1  # nothing to do
            continue  # next document
        store.delete({"doc_id": doc.doc_id})  # remove stale chunks of an edited document
        chunks = chunk_document(doc.text, {**doc.metadata, "doc_hash": doc_hash},  # ACL metadata is inherited
                                # chunking from the arguments, else from the settings
                                strategy=strategy or s.chunk_strategy, size=size or s.chunk_size,
                                # overlap 0 is allowed, so only None falls back to the setting
                                overlap=overlap if overlap is not None else s.chunk_overlap,
                                embed_fn=emb.embed_documents)  # only the semantic strategy uses embed_fn
        if not chunks:  # empty document
            continue  # nothing to store
        vectors = emb.embed_documents([c.text for c in chunks])  # one vector per chunk (batched)
        records = [Record(f"{doc.doc_id}#{c.metadata['chunk_index']}", c.text, c.metadata, v)  # id "fin-004#0"
                   for c, v in zip(chunks, vectors)]  # one record per chunk, with its vector
        store.upsert(records)  # write
        stats["indexed"] += 1  # new or changed document
        stats["chunks"] += len(records)  # count
        log.info("ingested %s (%d chunks)", doc.doc_id, len(records))  # progress
    # documents removed from the corpus: drop their chunks too, so deleted content cannot be retrieved
    gone = {r.metadata.get("doc_id") for r in store.iter_records()} - seen  # stored but no longer in the corpus
    for doc_id in sorted(d for d in gone if d):  # each removed document
        store.delete({"doc_id": doc_id})  # remove its chunks
        log.info("removed %s (no longer in the corpus)", doc_id)  # visible in the log
    stats["removed"] = len([d for d in gone if d])  # how many were removed
    return stats  # summary
