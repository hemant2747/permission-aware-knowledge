"""k1/acl.py - the access-control model: who may read which chunk.

Purpose
    A user may read a chunk if and only if ALL of these hold:
      1. same tenant                          (hard isolation between customers / companies)
      2. user's groups intersect allowed_groups (department or project membership)
      3. user's clearance >= sensitivity        (0 public .. 3 restricted; a missing label counts as 3)
      4. the document is not revoked            (urgent removals after indexing: legal hold, leaked file, ...)

    The same rule is written twice, on purpose:
      * acl_filter(user) -> a MongoDB-style filter pushed INTO the vector search and the BM25 search
                            (pre-retrieval: forbidden chunks are never scored, ranked or seen by the model)
      * can_read(user, meta) -> a Python predicate applied again to every retrieved chunk
                            (post-retrieval: catches stale metadata, filter bugs, revocations)
    Two independent implementations of one policy = defence in depth. tests/test_k1.py checks they agree for every
    user and every chunk. If the post-check ever denies something, the pre-filter has a bug: agents.acl_recheck
    counts it (k1.post_filter_denials, shown on /metrics) - that number must stay 0.

Outcome
    get_user("erin") -> User(id="erin", tenant="acme", groups=["all-staff"], clearance=1, ...)
    acl_filter(user) -> {"tenant": "acme", "allowed_groups": {"$in": [...]}, "sensitivity": {"$lte": 1}, ...}
    can_read(user, metadata) -> (True, "ok") | (False, "tenant_mismatch" | "acl_mismatch" | "clearance" | "revoked")

Data
    DATA_DIR/users.json         the sample users (copied from ai/seed/users.json; the eval suite and CLI use them)
    DATA_DIR/revoked_docs.json  ["fin-004", ...] - documents removed from every answer immediately, no re-index needed
    Both are re-read when the file changes (keyed by modification time), so edits apply without a restart.

Used by
    k1/agents.py, k1/graph.py (ask_k1 by user id), agent_api/routes.py (User from the backend's principal),
    tests/test_k1.py.
"""
from __future__ import annotations  # postponed annotations

import json  # users.json, revoked_docs.json
from functools import lru_cache  # cache parsed files per modification time
from pathlib import Path  # file paths

from pydantic import BaseModel, Field  # validated user model

from core.config import get_settings  # DATA_DIR


# used by agent_api/routes.py (UserIn, _scope); k1/agents.py (_user); k1/graph.py (ask_k1, initial_state, stream_k1); used here by
#   acl_filter, can_read, get_user
class User(BaseModel):
    """The identity a request runs as. In the API it comes from the backend's validated token, never from the
    request body a browser could edit."""

    id: str  # user id, e.g. "erin"
    tenant: str  # company / customer; documents of other tenants are invisible
    groups: list[str] = Field(default_factory=list)  # e.g. ["all-staff", "finance"]
    clearance: int = 0  # 0..3; may read documents with sensitivity <= clearance
    title: str = ""  # job title (display only)


def _mtime(p: Path) -> int:  # used here by revoked_docs, users
    """Modification time in ns, or 0 when the file does not exist (cache key)."""
    try:  # the file may be deleted at any time (ai/data/ is a working folder)
        return p.stat().st_mtime_ns  # changes whenever the file is written
    except OSError:  # missing
        return 0  # "no file"


# used here by revoked_docs, users
@lru_cache(maxsize=8)
# -> the parsed JSON file; cached per (path, modification time), so an edit is picked up at once
def _read_json(path: str, mtime: int):
    """Parse a JSON file once per modification time (mtime is part of the cache key on purpose)."""
    return json.loads(Path(path).read_text(encoding="utf-8")) if mtime else None  # None when the file is missing


def users() -> dict[str, dict]:  # used here by get_user
    """All users from DATA_DIR/users.json: {"erin": {"tenant": ..., "groups": [...], "clearance": 1, ...}}."""
    p = Path(get_settings().data_dir) / "users.json"  # copied from ai/seed/users.json
    return _read_json(str(p), _mtime(p)) or {}  # {} when missing (bootstrap restores it within seconds)


# used by k1/graph.py (ask_k1); scripts/chunking_experiment.py (_sweep); scripts/doctor.py (acl_ok); tested in test_agent_api.py,
#   test_k1.py
def get_user(user_id: str) -> User:
    """The User for an id from users.json; KeyError for an unknown id."""
    u = users().get(user_id)  # raw entry
    if u is None:  # not in the file
        raise KeyError(f"unknown user {user_id}")  # the CLI and eval only use known ids
    return User(id=user_id, **{k: u[k] for k in ("tenant", "groups", "clearance", "title") if k in u})  # validated


def revoked_docs() -> set[str]:  # used by agent_api/routes.py (_scope, admin_stats); used here by acl_filter, can_read
    """Document ids that must not be returned to anyone, effective immediately (no re-index)."""
    p = Path(get_settings().data_dir) / "revoked_docs.json"  # copied from ai/seed/revoked_docs.json
    return set(_read_json(str(p), _mtime(p)) or [])  # set() when missing or empty


# used by agent_api/routes.py (document, documents); k1/agents.py (graph_context, retrieve_source); scripts/chunking_experiment.py
#   (_sweep); scripts/doctor.py (acl_ok); tested in test_k1.py
def acl_filter(user: User, extra: dict | None = None) -> dict:
    """The policy as a search filter (pre-retrieval). Every retrieval path uses this one function, so the tenant
    clause can never be forgotten in one of them."""
    f: dict = {  # all clauses must hold (implicit AND)
        "tenant": user.tenant,  # 1. same tenant
        "allowed_groups": {"$in": user.groups},  # 2. any of the user's groups is allowed (array field)
        "sensitivity": {"$lte": user.clearance},  # 3. not more sensitive than the user's clearance
    }
    rev = revoked_docs()  # 4. urgent removals
    if rev:  # only add the clause when there is something to exclude
        f["doc_id"] = {"$nin": sorted(rev)}  # sorted: same filter -> same cache key
    if extra:  # e.g. {"department": "hr"} from one department retriever
        f = {"$and": [f, extra]}  # the ACL part can never be overridden by the extra part
    return f  # used by Retriever (dense + BM25), graph_context, documents listing


# used by agent_api/routes.py (document); k1/agents.py (acl_recheck, deny_probe); tested in test_k1.py
def can_read(user: User, meta: dict) -> tuple[bool, str]:
    """The policy as a Python predicate (post-retrieval). Returns (allowed, reason)."""
    if meta.get("tenant") != user.tenant:  # 1. other tenant (or no tenant label at all)
        return False, "tenant_mismatch"  # hard isolation
    if not set(meta.get("allowed_groups") or []) & set(user.groups):  # 2. no shared group (missing list = nobody)
        return False, "acl_mismatch"  # not in an allowed group
    if int(meta.get("sensitivity", 3)) > user.clearance:  # 3. missing label => most restrictive (fail closed)
        return False, "clearance"  # too sensitive for this user
    if meta.get("doc_id") in revoked_docs():  # 4. revoked after indexing
        return False, "revoked"  # removed for everyone
    return True, "ok"  # all four rules passed
