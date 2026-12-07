"""core/vectorstore/base.py - the vector store contract shared by the JSON and MongoDB backends.

Purpose
    Define the data types (Record, Hit), the VectorStore protocol every backend implements, the
    EmbeddingMismatch error, and the metadata filter language.

    The filter language is a subset of MongoDB query syntax, so the exact same filter dict works in:
      * the JSON store (evaluated in Python by match_filter below)
      * MongoDB find() (client mode)
      * MongoDB $vectorSearch "filter" (atlas mode)
    Supported: equality, $eq $ne $in $nin $lt $lte $gt $gte $exists, $and $or.
    Array fields follow MongoDB semantics: {"allowed_groups": {"$in": ["finance"]}} matches when ANY element
    of the stored array is in the list. That one rule is what makes the K1 ACL filter work everywhere.

Outcome
    match_filter({"tenant": "acme", "allowed_groups": ["finance"], "sensitivity": 1},
                 {"tenant": "acme", "allowed_groups": {"$in": ["all-staff", "finance"]}, "sensitivity": {"$lte": 2}})
        -> True
    prefix_filter({"tenant": "acme"}) -> {"metadata.tenant": "acme"}   (MongoDB stores metadata in a sub-document)

Used by
    core/vectorstore/__init__.py (re-exports), json_store.py, mongo_store.py, core/retrieval.py (BM25 pre-filter),
    k1/acl.py (the ACL filter is written in this language), tests/test_k1.py (pre/post filter parity).
"""
from __future__ import annotations  # postponed annotations

from dataclasses import dataclass, field  # light data containers
from typing import Any, Iterator, Protocol, runtime_checkable  # typing for the protocol


# used by core/vectorstore/json_store.py (JsonVectorStore.__init__, JsonVectorStore._load, JsonVectorStore.get);
#   core/vectorstore/mongo_store.py (MongoVectorStore.get, MongoVectorStore.iter_records, MongoVectorStore.search); used here by
#   Hit, VectorStore.get, VectorStore.iter_records, VectorStore.upsert
@dataclass
class Record:  # one stored chunk: id, text, metadata (ACL fields), vector
    """One item in a collection: a document chunk with its ACL metadata."""

    id: str  # unique id: "<doc_id>#<chunk_index>", e.g. "hr-002#1"
    text: str  # the text that was embedded and is returned to the caller
    metadata: dict[str, Any] = field(default_factory=dict)  # filterable: tenant, allowed_groups, sensitivity, ...
    vector: list[float] | None = None  # the embedding (None when a backend returns records without vectors)


# used by core/vectorstore/json_store.py (JsonVectorStore.search); core/vectorstore/mongo_store.py (MongoVectorStore.search); used
#   here by VectorStore.search; tested in test_platform.py
@dataclass
class Hit:  # one search result: the record, its score, and which search found it (dense / bm25)
    """A search result: the record and its score (cosine -1..1 for dense search; BM25, fused or reranked scores
    after core/retrieval.py - higher is always better)."""

    record: Record  # the matching record
    score: float  # similarity / relevance to the query
    source: str = "dense"  # which stage produced the score: dense | bm25 | fused


@runtime_checkable  # allows isinstance(obj, VectorStore) checks
# what every store offers (JsonVectorStore, MongoVectorStore): the rest of the code only uses these methods
class VectorStore(Protocol):
    """What every backend provides. Application code only uses these methods."""

    collection: str  # collection name, e.g. "kb"

    # used by core/ingest.py (ingest); tested in test_platform.py
    def upsert(self, records: list[Record]) -> int: ...  # insert or replace by id; returns how many
    # used by core/retrieval.py (retrieve); k1/agents.py (deny_probe)
    def search(self, vector: list[float], k: int, filter: dict | None = None) -> list[Hit]: ...  # top-k by cosine
    def get(self, ids: list[str]) -> list[Record]: ...  # fetch by id
    # used by agent_api/routes.py (admin_stats, document, documents); core/graphrag.py (build_graph); core/ingest.py (ingest);
    #   core/retrieval.py (__init__); k1/agents.py (graph_context); tested in test_k1.py, test_platform.py
    def iter_records(self, filter: dict | None = None) -> Iterator[Record]: ...  # scan (optionally filtered)
    # used by core/ingest.py (ingest)
    def delete(self, filter: dict) -> int: ...  # delete matching records; returns how many
    # used by agent_api/routes.py (admin_stats); core/bootstrap.py (_stale_stores, ingest, needs_ingest); core/ingest.py (ingest);
    #   scripts/doctor.py (acl_ok, main); tested in test_platform.py
    def count(self, filter: dict | None = None) -> int: ...  # number of (matching) records
    # used by core/bootstrap.py (ingest); tested in test_platform.py
    def reset(self) -> None: ...  # drop everything and adopt the current embedding fingerprint (ingest --force)

    # used by agent_api/routes.py (_scope, admin_ingest, admin_stats); core/bootstrap.py (ingest); core/retrieval.py (bm25_for);
    #   tested in test_platform.py
    @property
    def version(self) -> int: ...  # write counter: derived indexes (BM25) and caches key on it


# used by core/vectorstore/json_store.py (JsonVectorStore._check, JsonVectorStore.upsert); core/vectorstore/mongo_store.py
#   (MongoVectorStore._check, MongoVectorStore.upsert)
class EmbeddingMismatch(RuntimeError):
    """Raised when a collection was built with a different embedding model/dimension than the current config."""


# --------------------------------------------------------------------------- #
# Filter evaluation (Python side)                                              #
# --------------------------------------------------------------------------- #
def _cmp(stored: Any, op: str, arg: Any) -> bool:  # used here by match_filter
    """Apply one operator to one stored value (or list of values) the way MongoDB does."""
    values = stored if isinstance(stored, list) else [stored]  # treat scalars as one-element lists
    if op == "$eq":  # equality
        return any(v == arg for v in values) or stored == arg  # any element equal, or the whole array equal
    if op == "$ne":  # not equal
        return not _cmp(stored, "$eq", arg)  # negation of $eq
    if op == "$in":  # membership
        return any(v in arg for v in values)  # any stored element appears in the given list
    if op == "$nin":  # not in the list
        return not any(v in arg for v in values)  # no stored element appears in the list
    if op == "$exists":  # field present or absent
        return (stored is not None) == bool(arg)  # field present (not None) or absent
    try:  # ordering operators: compare each element, ignore missing values
        if op == "$lt":  # less than
            return any(v is not None and v < arg for v in values)  # any element below arg
        if op == "$lte":  # less or equal
            return any(v is not None and v <= arg for v in values)  # any element at or below arg
        if op == "$gt":  # greater than
            return any(v is not None and v > arg for v in values)  # any element above arg
        if op == "$gte":  # greater or equal
            return any(v is not None and v >= arg for v in values)  # any element at or above arg
    except TypeError:  # comparing incompatible types (str < int): no match, like MongoDB
        return False  # incomparable types never match
    raise ValueError(f"unsupported filter operator {op}")  # anything else is a programming error


# used by core/vectorstore/json_store.py (JsonVectorStore.delete, JsonVectorStore.iter_records, JsonVectorStore.mask); tested in
#   test_k1.py
def match_filter(meta: dict[str, Any], flt: dict | None) -> bool:
    """True if a record's metadata satisfies a MongoDB-style filter (all top-level conditions must hold)."""
    if not flt:  # no filter: everything matches
        return True  # empty filter
    for key, cond in flt.items():  # each condition
        if key == "$and":  # every sub-filter must match
            if not all(match_filter(meta, c) for c in cond):  # an $and branch failed
                return False  # no match
        elif key == "$or":  # at least one sub-filter must match
            if not any(match_filter(meta, c) for c in cond):  # no $or branch matched
                return False  # no match
        else:  # a plain value: equality
            stored = meta.get(key)  # value of the field (None if absent)
            if isinstance(cond, dict) and cond and all(k.startswith("$") for k in cond):  # {"$in": [...], ...}
                if not all(_cmp(stored, op, arg) for op, arg in cond.items()):  # an operator failed
                    return False  # no match
            elif not _cmp(stored, "$eq", cond):  # plain value means equality
                return False  # value differs
    return True  # every condition held


# used by core/vectorstore/mongo_store.py (MongoVectorStore.count, MongoVectorStore.delete, MongoVectorStore.iter_records)
def prefix_filter(flt: dict | None, prefix: str = "metadata.") -> dict:
    """Rewrite {"tenant": "acme"} -> {"metadata.tenant": "acme"} for MongoDB (metadata is a sub-document)."""
    if not flt:  # no filter
        return {}  # MongoDB empty filter
    out: dict[str, Any] = {}  # rewritten filter
    for k, v in flt.items():  # each key
        if k in ("$and", "$or"):  # recurse into logical operators
            out[k] = [prefix_filter(c, prefix) for c in v]  # rewrite the nested filters
        else:  # no prefix filter on this field: compare normally
            out[prefix + k] = v  # field names get the prefix; conditions stay as they are
    return out  # the MongoDB filter
