"""core/vectorstore/__init__.py - vector store factory: VECTOR_BACKEND=json|mongo picks the implementation.

Purpose
    Application code only calls get_store("kb") and talks to the VectorStore protocol, so moving
    from JSON files in the repo to MongoDB is a .env change plus a re-ingest - no code change.

Outcome
    get_store(name)  -> JsonVectorStore (data/vectors/<name>.json) or MongoVectorStore (collection <name>)
    get_mongo_db()   -> shared MongoDB database handle (also used by core/audit.py for AUDIT_BACKEND=mongo)
    reset_stores()   -> forget cached stores and the client (core.reset_all(); core/bootstrap.py after a delete)
    cached_stores()  -> the store objects built so far (core/bootstrap.py checks their files still exist)

Used by
    core/retrieval.py, core/ingest.py, core/graphrag.py, k1/agents.py, scripts/doctor.py,
    agent_api/main.py (/ready), core/audit.py, core/__init__.py, core/bootstrap.py (heal), tests.

Uses
    core/config.py (VECTOR_BACKEND, paths, Mongo settings), core/embeddings.py (fingerprint),
    json_store.py, mongo_store.py, base.py.
"""
from __future__ import annotations  # postponed annotations

from functools import lru_cache  # one MongoDB client per process

from ..config import get_settings  # backend choice and connection settings
from ..embeddings import fingerprint  # identifies the current embedding space
from .base import EmbeddingMismatch, Hit, Record, VectorStore, match_filter, prefix_filter  # re-exported names

# names other modules may import from core.vectorstore
__all__ = ["get_store", "get_mongo_db", "reset_stores", "cached_stores", "Hit", "Record", "VectorStore", "EmbeddingMismatch",
           "match_filter", "prefix_filter"]  # filter helpers (shared by both stores and by the BM25 index)


# used here by get_mongo_db, get_store, reset_stores
@lru_cache(maxsize=1)  # a MongoClient holds a connection pool: create it once
def _client():  # -> the one MongoClient of this process (MONGO_URI; created on first use)
    from .mongo_store import mongo_client  # imported lazily so the JSON mode never needs pymongo

    return mongo_client(get_settings().mongo_uri)  # client for MONGO_URI


def get_mongo_db():  # used by core/audit.py (AuditLog.__init__); core/graphrag.py (KnowledgeGraph.save, mongo_neighborhood)
    """Shared MongoDB database handle (vector store and audit log use the same client)."""
    return _client()[get_settings().mongo_db]  # database MONGO_DB


# used here by cached_stores, get_store, reset_stores
_STORES: dict[str, VectorStore] = {}  # cache: collection name -> store object


# used by agent_api/main.py (ready); agent_api/routes.py (_scope, admin_ingest, admin_stats); core/bootstrap.py (ingest,
#   needs_ingest); core/graphrag.py (build_graph); core/ingest.py (ingest); core/retrieval.py (Retriever.__init__); k1/agents.py
#   (deny_probe, graph_context); scripts/doctor.py (acl_ok, main); tested in test_k1.py, test_platform.py
def get_store(collection: str) -> VectorStore:
    """Return the store for a collection, built for the configured backend (cached per process)."""
    if collection in _STORES:  # reuse: the JSON store keeps its matrix in memory
        return _STORES[collection]  # cached store
    s = get_settings()  # current configuration
    if s.vector_backend == "json":  # JSON files in the repo
        from .json_store import JsonVectorStore  # imported only when needed

        store: VectorStore = JsonVectorStore(collection, s.vector_dir, fingerprint(), s.embedding_dim)  # file-backed
    else:  # VECTOR_BACKEND=mongo
        from .mongo_store import MongoVectorStore  # imported only when needed

        # one collection per name in MONGO_DB, tagged with the embeddings that fill it
        store = MongoVectorStore(collection, client=_client(), db=s.mongo_db, fingerprint=fingerprint(),
                                 # vector length, Atlas or local search, and the name of the search index
                                 dim=s.embedding_dim, mode=s.mongo_vector_mode, index_name=s.mongo_vector_index,
                                 filter_fields=s.filter_fields)  # MongoDB-backed
    _STORES[collection] = store  # cache it
    return store  # the store for this collection


def cached_stores() -> dict[str, VectorStore]:  # used by core/bootstrap.py (_stale_stores)
    """A copy of the cache: collection name -> store object built in this process."""
    return dict(_STORES)  # copy: the caller may reset the cache while looking at it


def reset_stores() -> None:  # used by core/bootstrap.py (heal)
    """Forget cached stores and the MongoDB client (after switching VECTOR_BACKEND at runtime)."""
    _STORES.clear()  # forget stores
    _client.cache_clear()  # forget the MongoDB client
