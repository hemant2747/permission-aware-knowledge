"""core/vectorstore/mongo_store.py - VECTOR_BACKEND=mongo: MongoDB collections with vector search.

Purpose
    Same contract as the JSON store, backed by MongoDB. One collection per logical index; document shape:

    {"_id": "hr-002#0", "text": "...", "metadata": {"tenant": "acme", "allowed_groups": ["all-staff"], ...},
     "embedding": [0.012, -0.08, ...], "embedding_fp": "ollama:nomic-embed-text:768"}

    MONGO_VECTOR_MODE
      atlas   $vectorSearch (HNSW, approximate). Works on MongoDB Atlas, on the local Docker image
              mongodb/mongodb-atlas-local (docker-compose.yml), and on MongoDB 8.2+ with mongot.
              Fields used in filters must be declared in the index (MONGO_FILTER_FIELDS); that lets the
              filter run *inside* the approximate search instead of after it.
      client  any MongoDB: MongoDB applies the metadata filter with ordinary indexes, Python computes
              exact cosine on the survivors. Good for development and small collections.

Outcome
    MongoVectorStore(...).upsert / search / get / iter_records / count / delete / reset, plus
    ensure_indexes() which creates B-tree indexes for filter fields and, in atlas mode, the vector
    search index (and waits until it is queryable). Scores are reported as cosine in both modes.

Used by
    core/vectorstore/__init__.py (get_store when VECTOR_BACKEND=mongo; mongo_client also serves the
    audit log), scripts/ingest_knowledge.py (ensure_indexes), tests (via mongomock).

Uses
    core/vectorstore/base.py, numpy, pymongo ([mongo] extra) or mongomock in tests.
"""
from __future__ import annotations  # postponed annotations

import logging  # warn if the vector index does not become queryable
import time  # polling for index readiness
from typing import Iterator  # type hint

import numpy as np  # exact cosine in client mode

from .base import EmbeddingMismatch, Hit, Record, prefix_filter  # shared contract

# used here by MongoVectorStore._wait_queryable
log = logging.getLogger(__name__)  # logger "core.vectorstore.mongo_store"


def mongo_client(uri: str):  # tested in test_platform.py
    """Create a MongoDB client. 'mongomock://' gives an in-memory fake for unit tests."""
    if uri.startswith("mongomock://"):  # tests: no server needed
        import mongomock  # in-memory fake MongoDB

        return mongomock.MongoClient()  # client without a server
    from pymongo import MongoClient  # real driver ([mongo] extra)

    # bounded connection pool, fail fast if the server is unreachable, retry writes once on failover
    return MongoClient(uri, maxPoolSize=50, serverSelectionTimeoutMS=5000, retryWrites=True, appname="k1-knowledge")


class MongoVectorStore:  # tested in test_platform.py
    """Vector store backed by one MongoDB collection."""

    # keyword-only options after *
    # tested in test_platform.py
    def __init__(self, collection: str, *, client, db: str, fingerprint: str, dim: int, mode: str = "atlas",
                 # name of the Atlas search index, and the fields $vectorSearch may filter on
                 index_name: str = "vector_index", filter_fields: list[str] | None = None):
        self.collection = collection  # e.g. "kb"
        self.db = client[db]  # database handle
        self.coll = self.db[collection]  # collection handle
        self.fingerprint, self.dim, self.mode = fingerprint, dim, mode  # current embedding space and search mode
        self.index_name = index_name  # Atlas vector search index name
        self.filter_fields = filter_fields or []  # metadata fields declared as filters
        self._indexes_ok = False  # ensure_indexes() runs once per process
        self._versions = self.db["store_versions"]  # {_id: <collection>, version: n}: shared by every process

    # used by agent_api/routes.py (_scope, admin_ingest, admin_stats); core/bootstrap.py (ingest); core/retrieval.py (bm25_for);
    #   tested in test_platform.py
    @property
    def version(self) -> int:  # -> grows with every write (stored in the collection's meta document)
        """Write counter kept in MongoDB, so an ingest run by another process also invalidates caches here."""
        doc = self._versions.find_one({"_id": self.collection})  # one small document per collection
        return int(doc["version"]) if doc else 0  # 0 before the first write

    def _bump(self) -> None:  # used here by MongoVectorStore.delete, MongoVectorStore.reset, MongoVectorStore.upsert
        """Increase the write counter after a change (BM25 index and semantic cache key on it)."""
        self._versions.update_one({"_id": self.collection}, {"$inc": {"version": 1}}, upsert=True)  # atomic

    # ------------------------------------------------------------------ setup
    def _check(self) -> None:  # used here by MongoVectorStore.search, MongoVectorStore.upsert
        """Refuse to mix vectors from different embedding models (looks at any stored document)."""
        doc = self.coll.find_one({"embedding_fp": {"$exists": True}}, {"embedding_fp": 1})  # any stored document
        if doc and doc["embedding_fp"] != self.fingerprint:  # stored with another model
            raise EmbeddingMismatch(  # tell the user how to fix it
                # refuse to mix vectors of two embedding models
                f"MongoDB collection '{self.collection}' holds vectors from '{doc['embedding_fp']}', the current config is "
                f"'{self.fingerprint}'. Rebuild it: python -m scripts.ingest_knowledge --force")  # the fix, in the error message

    # used by agent_api/main.py (ready); scripts/doctor.py (main)
    @property
    def stored_fingerprint(self) -> str | None:  # -> the embeddings that filled this collection (None when it is new)
        """Fingerprint of the stored vectors, or None for an empty collection."""
        doc = self.coll.find_one({"embedding_fp": {"$exists": True}}, {"embedding_fp": 1})  # any stored document
        return doc["embedding_fp"] if doc else None  # None when empty

    def ensure_indexes(self) -> None:  # used by core/ingest.py (ingest); used here by MongoVectorStore.upsert
        """Idempotent: B-tree indexes for filter fields, plus the vector search index in atlas mode."""
        if self._indexes_ok:  # already done in this process
            return  # nothing to do
        for f in self.filter_fields:  # each filter field
            self.coll.create_index(f"metadata.{f}")  # speeds up client-mode filtering and admin queries
        if self.mode == "atlas":  # vector search index needed
            from pymongo.operations import SearchIndexModel  # vector search index definition

            existing = {i["name"] for i in self.coll.list_search_indexes()}  # indexes already on the collection
            if self.index_name not in existing:  # create it once
                # the vector field plus one "filter" entry per metadata field we want to filter on
                fields = [{"type": "vector", "path": "embedding", "numDimensions": self.dim, "similarity": "cosine"}]
                # filter fields inside the index
                fields += [{"type": "filter", "path": f"metadata.{f}"} for f in self.filter_fields]
                # create the vectorSearch index
                self.coll.create_search_index(SearchIndexModel(definition={"fields": fields}, name=self.index_name,
                                                               type="vectorSearch"))  # an Atlas Vector Search index
            self._wait_queryable()  # index builds asynchronously; wait so the next search works
        self._indexes_ok = True  # remember for this process

    def _wait_queryable(self, timeout_s: int = 120) -> None:  # used here by MongoVectorStore.ensure_indexes
        """Poll until the vector index reports queryable (or give up after timeout_s with a warning)."""
        deadline = time.time() + timeout_s  # give up after timeout_s
        while time.time() < deadline:  # poll
            idx = list(self.coll.list_search_indexes(self.index_name))  # current index status
            if idx and idx[0].get("queryable"):  # ready
                return  # done
            time.sleep(2)  # check again in two seconds
        log.warning("vector index %s not queryable after %ss", self.index_name, timeout_s)  # searches may fail until it is ready

    # ------------------------------------------------------------------ writes
    def upsert(self, records: list[Record]) -> int:  # used by core/ingest.py (ingest); tested in test_platform.py
        """Insert or replace documents by _id."""
        self._check()  # do not mix embedding spaces
        for r in records:  # each record
            if len(r.vector or []) != self.dim:  # wrong size means wrong model or EMBEDDING_DIM
                # refuse wrong-sized vectors
                raise EmbeddingMismatch(f"vector has {len(r.vector or [])} dims, EMBEDDING_DIM is {self.dim}")
            # one document per chunk, replaced when it already exists
            self.coll.replace_one({"_id": r.id}, {"_id": r.id, "text": r.text, "metadata": r.metadata,
                                                  # vector stored as a plain list of floats
                                                  "embedding": [float(x) for x in r.vector],
                                                  "embedding_fp": self.fingerprint}, upsert=True)  # insert if new
        # make sure the search index exists
        if records and self.mode == "atlas" and not type(self.coll).__module__.startswith("mongomock"):
            self.ensure_indexes()  # first write creates the collection; now the search index can be created
        if records:  # something changed
            self._bump()  # new version
        return len(records)  # how many were written

    def delete(self, filter: dict) -> int:  # used by core/ingest.py (ingest)
        """Delete documents whose metadata matches the filter."""
        n = self.coll.delete_many(prefix_filter(filter)).deleted_count  # number deleted
        if n:  # something changed
            self._bump()  # new version
        return n  # how many were removed

    def reset(self) -> None:  # used by core/bootstrap.py (ingest); tested in test_platform.py
        """Delete every document (ingest --force). The vector index itself is kept."""
        self.coll.delete_many({})  # keep the collection and its indexes
        self._bump()  # new version

    # ------------------------------------------------------------------ reads
    # used by core/retrieval.py (retrieve); k1/agents.py (deny_probe)
    def search(self, vector: list[float], k: int, filter: dict | None = None) -> list[Hit]:
        """Top-k by cosine similarity, optionally filtered."""
        self._check()  # query vectors must come from the same model
        mf = prefix_filter(filter)  # {"type": ...} -> {"metadata.type": ...}
        if self.mode == "atlas":  # approximate search on the HNSW index
            # $vectorSearch: the query vector against the "embedding" field ...
            stage = {"index": self.index_name, "path": "embedding", "queryVector": [float(x) for x in vector],
                     "numCandidates": max(20 * k, 100),  # how many neighbours HNSW explores (recall vs speed)
                     "limit": k}  # how many results to return
            if mf:  # filter present
                stage["filter"] = mf  # pre-filter inside the vector search
            pipeline = [{"$vectorSearch": stage},  # search, then shape the output
                        # return text, metadata and the similarity score only
                        {"$project": {"text": 1, "metadata": 1, "score": {"$meta": "vectorSearchScore"}}}]
            # vectorSearchScore for cosine is (1 + cos) / 2; convert back so both backends report cosine
            return [Hit(Record(str(d["_id"]), d["text"], d.get("metadata", {})), 2 * float(d["score"]) - 1)
                    for d in self.coll.aggregate(pipeline)]  # one Hit per result
        # client mode: MongoDB filters with normal indexes, Python ranks exactly
        docs = list(self.coll.find(mf, {"text": 1, "metadata": 1, "embedding": 1}))
        if not docs:  # nothing matches the filter
            return []  # no hits
        m = np.asarray([d["embedding"] for d in docs], dtype=np.float32)  # candidate vectors
        q = np.asarray(vector, dtype=np.float32)  # query vector
        q /= np.linalg.norm(q) or 1.0  # normalise the query
        scores = m @ q / (np.linalg.norm(m, axis=1) + 1e-9)  # cosine (stored vectors normalised anyway)
        top = np.argsort(-scores, kind="stable")[:k]  # best k
        # best k as Hits
        return [Hit(Record(str(docs[i]["_id"]), docs[i]["text"], docs[i].get("metadata", {})), float(scores[i])) for i in top]

    # -> the records with these ids, in the order asked; part of the VectorStore interface
    def get(self, ids: list[str]) -> list[Record]:
        """Fetch documents by id, in the given order."""
        docs = {d["_id"]: d for d in self.coll.find({"_id": {"$in": ids}})}  # id -> document
        # in the requested order
        return [Record(str(docs[i]["_id"]), docs[i]["text"], docs[i].get("metadata", {}), docs[i].get("embedding"))
                for i in ids if i in docs]  # ids that do not exist are skipped

    # used by agent_api/routes.py (admin_stats, document, documents); core/graphrag.py (build_graph); core/ingest.py (ingest);
    #   core/retrieval.py (__init__); k1/agents.py (graph_context); tested in test_k1.py, test_platform.py
    def iter_records(self, filter: dict | None = None) -> Iterator[Record]:
        """Iterate over (matching) documents without their vectors."""
        for d in self.coll.find(prefix_filter(filter), {"text": 1, "metadata": 1}):  # each matching document
            yield Record(str(d["_id"]), d["text"], d.get("metadata", {}))  # as a Record

    # used by agent_api/routes.py (admin_stats); core/bootstrap.py (_stale_stores, ingest, needs_ingest); core/ingest.py (ingest);
    #   scripts/doctor.py (acl_ok, main); tested in test_platform.py
    def count(self, filter: dict | None = None) -> int:
        """Number of (matching) documents."""
        return self.coll.count_documents(prefix_filter(filter))  # server-side count
