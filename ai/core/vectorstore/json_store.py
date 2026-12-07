"""core/vectorstore/json_store.py - VECTOR_BACKEND=json: each collection is one plain JSON file in the repo.

Purpose
    A zero-infrastructure vector database. The file layout:

    data/vectors/<collection>.json
    {"manifest": {"collection": "kb", "fingerprint": "hash:feature-hash-v1:384", "dim": 384,
                  "count": 60, "version": 3, "updated": "2026-12-06T08:30:00+00:00"},
     "records": [
      {"id": "hr-002#0", "text": "[Parental Leave Policy > Primary caregiver]\n...",
       "metadata": {"tenant": "acme", "allowed_groups": ["all-staff"], "sensitivity": 0, ...},
       "embedding": [0.0123, ...]},
      ...
     ]}

    Why a JSON file:
    * zero infrastructure - clone the repo and the knowledge base is already there;
    * reviewable - one record per line, so a changed document is a small diff in a merge request;
    * exact search - brute-force cosine over a NumPy matrix is exact (recall 1.0) and takes well under
      a millisecond for hundreds of records. Beyond ~100k records switch to VECTOR_BACKEND=mongo.

Outcome
    JsonVectorStore("kb", Path("data/vectors"), fingerprint, dim) loads data/vectors/kb.json
    (if present) into memory; upsert/delete/reset rewrite the file atomically; search returns top-k Hits.
    .version increases on every write: the BM25 index and the semantic cache key on it, so they are
    invalidated automatically after ingestion.

Performance
    The ACL filter is evaluated in Python per record. Users share a handful of permission combinations
    (tenant x groups x clearance), so the boolean mask of each filter is cached per (version, filter):
    the guide measured filtered search at 100k chunks going from 250 ms to 16 ms with this cache.

Safety
    Writes are atomic (write a temp file, then os.replace), so a crash never leaves a half-written file.
    One process writes at a time; for several writers use the MongoDB backend.
    The stored fingerprint is checked on every search/upsert: vectors from another model are refused.

Used by
    core/vectorstore/__init__.py (get_store when VECTOR_BACKEND=json), tests/test_platform.py.

Uses
    core/vectorstore/base.py (Record, Hit, match_filter, EmbeddingMismatch), numpy.
"""
from __future__ import annotations  # postponed annotations

import json  # read and write the file
import os  # os.replace for atomic writes
import threading  # lock for thread safety inside one process
from datetime import datetime, timezone  # "updated" timestamp in the manifest
from pathlib import Path  # file paths
from typing import Iterator  # type hint for iter_records

import numpy as np  # vector maths

from .base import EmbeddingMismatch, Hit, Record, match_filter  # shared contract


class JsonVectorStore:  # tested in test_platform.py
    """Vector store backed by data/vectors/<collection>.json."""

    # tested in test_platform.py
    def __init__(self, collection: str, directory: Path, fingerprint: str, dim: int):  # dim = EMBEDDING_DIM
        self.collection = collection  # e.g. "kb"
        self.path = Path(directory) / f"{collection}.json"  # e.g. data/vectors/kb.json
        self.fingerprint, self.dim = fingerprint, dim  # what the *current* configuration produces
        self._lock = threading.RLock()  # re-entrant: methods holding the lock may call each other
        self._records: list[Record] = []  # all records, in file order
        self._index: dict[str, int] = {}  # id -> position in _records
        self._matrix = np.zeros((0, dim), dtype=np.float32)  # all vectors stacked: shape (n, dim)
        self._stored_fp: str | None = None  # fingerprint written in the file (None = empty/new)
        self._version = 0  # increases on every write (manifest "version")
        self._masks: dict[str, np.ndarray] = {}  # "version:filter" -> rows that match (see Performance above)
        self._load()  # read the file if it exists

    # used by agent_api/routes.py (_scope, admin_ingest, admin_stats); core/bootstrap.py (ingest); core/retrieval.py (bm25_for);
    #   tested in test_platform.py
    @property
    # -> a number that grows with every write (part of the semantic cache key: new index = no old answers)
    def version(self) -> int:
        """Write counter: changes after every upsert/delete/reset (derived indexes and caches key on it)."""
        return self._version  # persisted in the manifest, so it survives restarts

    # ------------------------------------------------------------------ io
    def _load(self) -> None:  # used here by JsonVectorStore.__init__
        """Read the JSON file into memory."""
        if not self.path.exists():  # new collection: start empty
            return  # nothing to load
        data = json.loads(self.path.read_text(encoding="utf-8"))  # whole file
        man = data.get("manifest", {})  # metadata block
        self._stored_fp = man.get("fingerprint")  # which embedding model built this file
        self._version = int(man.get("version", 0))  # last write version
        # id, text, metadata and vector of every stored chunk
        self._records = [Record(r["id"], r["text"], r.get("metadata", {}), r.get("embedding"))
                         for r in data.get("records", [])]  # one Record per stored item
        self._rebuild()  # build the id index and the vector matrix

    # used here by JsonVectorStore._load, JsonVectorStore.delete, JsonVectorStore.reset, JsonVectorStore.upsert
    def _rebuild(self) -> None:
        """Recompute the id index and the NumPy matrix after any change."""
        self._index = {r.id: i for i, r in enumerate(self._records)}  # id -> row number
        vecs = [r.vector for r in self._records]  # list of vectors
        # empty matrix keeps the right width
        self._matrix = np.asarray(vecs, dtype=np.float32) if vecs else np.zeros((0, self.dim), dtype=np.float32)

    def _check(self) -> None:  # used here by JsonVectorStore.search, JsonVectorStore.upsert
        """Refuse to work with vectors from a different embedding model."""
        if self._stored_fp and self._stored_fp != self.fingerprint:  # file built by another model
            raise EmbeddingMismatch(  # tell the user how to fix it
                # refuse to mix vectors of two embedding models
                f"{self.path.name} was built with embeddings '{self._stored_fp}' but the current config is "
                f"'{self.fingerprint}'. Rebuild it: python -m scripts.ingest_knowledge --force")  # the fix, in the error message

    def _save(self) -> None:  # used here by JsonVectorStore.delete, JsonVectorStore.reset, JsonVectorStore.upsert
        """Write the whole collection: manifest on the first line, one record per line, atomically."""
        self._version += 1  # new version on every write
        manifest = {"collection": self.collection, "fingerprint": self.fingerprint, "dim": self.dim,  # first line of the file
                    "count": len(self._records), "version": self._version,  # header: how many records, index version ...
                    "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}  # ... and when the file was written
        # each record serialised compactly on its own line; vectors rounded to 6 decimals to keep the file small
        lines = [json.dumps({"id": r.id, "text": r.text, "metadata": r.metadata,
                             # vectors rounded to 6 decimals: a smaller file, no effect on ranking
                             "embedding": [round(float(x), 6) for x in (r.vector or [])]}, ensure_ascii=False)
                 for r in self._records]  # one line per record
        # assemble valid JSON by hand so that the layout is one record per line (diff-friendly)
        body = '{"manifest": ' + json.dumps(manifest) + ',\n "records": [\n  ' + ",\n  ".join(lines) + "\n ]}\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)  # create data/vectors/ if needed
        tmp = self.path.with_suffix(".json.tmp")  # write next to the target first
        tmp.write_text(body, encoding="utf-8")  # full new content
        os.replace(tmp, self.path)  # atomic swap on Windows and POSIX: readers see old or new, never half
        self._stored_fp = self.fingerprint  # the file now carries the current fingerprint

    # ------------------------------------------------------------------ writes
    def upsert(self, records: list[Record]) -> int:  # used by core/ingest.py (ingest); tested in test_platform.py
        """Insert new records or replace existing ones with the same id; then save."""
        with self._lock:  # one writer at a time
            self._check()  # do not mix embedding spaces
            for r in records:  # each new or changed record
                if len(r.vector or []) != self.dim:  # wrong vector size means wrong model or EMBEDDING_DIM
                    # refuse wrong-sized vectors
                    raise EmbeddingMismatch(f"vector has {len(r.vector or [])} dims, EMBEDDING_DIM is {self.dim}")
                if r.id in self._index:  # existing id: replace in place
                    self._records[self._index[r.id]] = r  # replace in place
                else:  # new id: append
                    self._index[r.id] = len(self._records)  # new position
                    self._records.append(r)  # append
            self._rebuild()  # refresh matrix and index
            self._save()  # persist
            return len(records)  # how many were written

    def delete(self, filter: dict) -> int:  # used by core/ingest.py (ingest)
        """Delete records whose metadata matches the filter; returns how many were removed."""
        with self._lock:  # one writer at a time
            keep = [r for r in self._records if not match_filter(r.metadata, filter)]  # records to keep
            n = len(self._records) - len(keep)  # removed count
            if n:  # only rewrite the file if something changed
                self._records = keep  # keep the rest
                self._rebuild()  # refresh index/matrix
                self._save()  # persist
            return n  # how many were deleted

    def reset(self) -> None:  # used by core/bootstrap.py (ingest); tested in test_platform.py
        """Empty the collection and adopt the current fingerprint (used by ingest --force)."""
        with self._lock:  # one writer at a time
            self._records, self._stored_fp = [], None  # forget records and the old fingerprint
            self._rebuild()  # empty matrix
            self._save()  # writes an empty collection with the new fingerprint

    # ------------------------------------------------------------------ reads
    # used by core/retrieval.py (retrieve); k1/agents.py (deny_probe)
    def search(self, vector: list[float], k: int, filter: dict | None = None) -> list[Hit]:
        """Exact top-k cosine search, optionally restricted by a metadata filter."""
        with self._lock:  # consistent snapshot while searching
            self._check()  # refuse a query vector from a different model
            if not self._records:  # empty collection
                return []  # nothing to search
            q = np.asarray(vector, dtype=np.float32)  # query as a NumPy vector
            q /= np.linalg.norm(q) or 1.0  # normalise (stored vectors are already normalised)
            scores = self._matrix @ q  # one dot product per record == cosine similarity
            if filter:  # PRE-filter: rows the filter excludes get -infinity and can never rank
                scores = np.where(self.mask(filter), scores, -np.inf)  # cached boolean mask
            order = np.argsort(-scores, kind="stable")[:k]  # best first; stable keeps file order on ties
            return [Hit(self._records[i], float(scores[i])) for i in order if np.isfinite(scores[i])]  # drop filtered

    def mask(self, filter: dict) -> np.ndarray:  # used here by JsonVectorStore.count, JsonVectorStore.search
        """Boolean array: True for rows whose metadata matches the filter (cached per version + filter)."""
        key = f"{self._version}:{json.dumps(filter, sort_keys=True, default=str)}"  # same filter, same data -> same mask
        m = self._masks.get(key)  # cached?
        if m is None or len(m) != len(self._records):  # not cached (or stale length)
            # which records pass the filter (vector of booleans)
            m = np.fromiter((match_filter(r.metadata, filter) for r in self._records), bool, len(self._records))
            if len(self._masks) > 256:  # bound the cache (a few permission scopes x a few departments)
                self._masks.clear()  # start over
            self._masks[key] = m  # remember
        return m  # True where the filter matches

    # -> the records with these ids (unknown ids are skipped); part of the VectorStore interface
    def get(self, ids: list[str]) -> list[Record]:
        """Records for the given ids, in the given order (unknown ids are skipped)."""
        return [self._records[self._index[i]] for i in ids if i in self._index]  # skip unknown ids

    # used by agent_api/routes.py (admin_stats, document, documents); core/graphrag.py (build_graph); core/ingest.py (ingest);
    #   core/retrieval.py (__init__); k1/agents.py (graph_context); tested in test_k1.py, test_platform.py
    def iter_records(self, filter: dict | None = None) -> Iterator[Record]:
        """Iterate over all (matching) records."""
        for r in list(self._records):  # copy so the caller may write while iterating
            if match_filter(r.metadata, filter):  # filter matches
                yield r  # return it

    # used by agent_api/routes.py (admin_stats); core/bootstrap.py (_stale_stores, ingest, needs_ingest); core/ingest.py (ingest);
    #   scripts/doctor.py (acl_ok, main); tested in test_platform.py
    def count(self, filter: dict | None = None) -> int:
        """Number of records (matching the filter if one is given)."""
        return int(self.mask(filter).sum()) if filter else len(self._records)  # fast path without a filter

    # used by agent_api/main.py (ready); scripts/doctor.py (main)
    @property
    def stored_fingerprint(self) -> str | None:  # -> the embeddings that built this file (None when the file is new)
        """Fingerprint written in the file (shown by /ready and scripts/doctor.py)."""
        return self._stored_fp  # None for a new collection
