"""core/cache.py - a semantic answer cache that is permission-aware.

Purpose
    A normal semantic cache returns a stored answer when a new question is close enough in embedding space.
    In a multi-user, ACL-filtered RAG system that is a data leak waiting to happen: the CFO asks about the
    acquisition, the answer is cached, an intern asks the same question and receives the CFO's answer.

    Fix: the cache key includes an ACL SCOPE FINGERPRINT - a hash of everything that decides what a user may
    see (tenant, groups, clearance), the index version (a re-ingest invalidates every entry) and the revocation
    list (an urgent legal hold invalidates too). Same question + same scope = hit; anything else = miss.
    Any cache in a permissioned system is part of the access-control surface.

Outcome
    scope = scope_fingerprint("acme", ["all-staff", "finance"], 2, index_version=7, revoked=["hr-005"])
    cache.get(scope, qvec) -> the cached response dict, or None
    cache.put(scope, qvec, response)
    cache.stats() -> {"hits": 3, "misses": 9, "scopes": 4, "entries": 9}

Production note
    This in-process cache is per replica. With several replicas use Redis (one sorted set or vector index per
    scope) with the same key; the TTL and the scope rule stay the same.

Used by
    agent_api/routes.py (/v1/ask), tests/test_platform.py, tests/test_agent_api.py.

Uses
    core/config.py (SEMANTIC_CACHE, SEMANTIC_CACHE_THRESHOLD, SEMANTIC_CACHE_TTL_S), numpy.
"""
from __future__ import annotations  # postponed annotations

import hashlib  # scope fingerprint
import threading  # concurrent requests
import time  # TTL
from dataclasses import dataclass  # cache entry

import numpy as np  # similarity

from .config import get_settings  # cache switches


# used by agent_api/routes.py (_scope); tested in test_platform.py
# -> a short hash: same tenant + groups + clearance + index version + revocations = same scope
def scope_fingerprint(tenant: str, groups: list[str], clearance: int, index_version: int,
                      # revoked documents change the scope, so an answer citing them is never reused
                      revoked: list[str] | None = None) -> str:
    """Hash of everything that decides what a user may see; part of every cache key."""
    raw = (f"{tenant}|{','.join(sorted(groups))}|{clearance}|v{index_version}|"  # identity + index version
           f"rev:{','.join(sorted(revoked or []))}")  # revocations change visibility without a re-index
    return hashlib.sha256(raw.encode()).hexdigest()[:16]  # short, opaque key


# used here by SemanticCache.__init__, SemanticCache.put
@dataclass  # one cached answer
class _Entry:  # query vector (unit length) + the response + when it was stored
    """One cached answer."""

    vec: np.ndarray  # normalised question vector
    value: dict  # the response that was returned
    expires: float  # time.time() after which the entry is ignored


class SemanticCache:  # used by agent_api/routes.py (cache); tested in test_platform.py
    """Answers bucketed by permission scope; a hit needs the same scope AND a near-identical question."""

    # used by agent_api/routes.py (cache); tested in test_platform.py
    # ttl_s: how long an answer may be reused (SEMANTIC_CACHE_TTL_S); max_entries: memory bound
    def __init__(self, ttl_s: int | None = None, max_entries: int = 5000):
        self.ttl = ttl_s  # seconds; None = SEMANTIC_CACHE_TTL_S at put() time
        self.max = max_entries  # per scope
        self._by_scope: dict[str, list[_Entry]] = {}  # scope -> entries
        self._lock = threading.Lock()  # get/put from several request threads
        self.hits = self.misses = 0  # counters for /metrics and the admin console

    # used here by SemanticCache.get, SemanticCache.put
    @staticmethod  # does not need the instance
    def _unit(vec: list[float]) -> np.ndarray:  # -> the vector scaled to length 1 (cosine similarity becomes a dot product)
        """Normalised float32 vector (so a dot product is the cosine)."""
        v = np.asarray(vec, dtype=np.float32)  # NumPy vector
        return v / (np.linalg.norm(v) or 1.0)  # unit length

    def get(self, scope: str, qvec: list[float]) -> dict | None:  # used by agent_api/routes.py (_cache_lookup, admin_cache_clear)
        """The cached response for a near-identical question in the SAME scope, or None."""
        s = get_settings()  # current switches
        if not s.semantic_cache:  # cache turned off
            return None  # always a miss
        now = time.time()  # for TTL
        q = self._unit(qvec)  # normalised question
        with self._lock:  # consistent view
            entries = [e for e in self._by_scope.get(scope, []) if e.expires > now]  # drop expired entries
            self._by_scope[scope] = entries  # keep the live ones
            if entries:  # something cached in this scope
                sims = np.asarray([float(e.vec @ q) for e in entries])  # cosine to each cached question
                i = int(sims.argmax())  # closest
                if sims[i] >= s.semantic_cache_threshold:  # close enough
                    self.hits += 1  # count
                    return entries[i].value  # the cached answer
            self.misses += 1  # count
            return None  # miss

    def put(self, scope: str, qvec: list[float], value: dict) -> None:  # used by agent_api/routes.py (_cache_put)
        """Remember a response for this scope (callers never cache refusals: they are cheap and may change)."""
        if not get_settings().semantic_cache:  # off
            return  # nothing stored
        ttl = self.ttl if self.ttl is not None else get_settings().semantic_cache_ttl_s  # lifetime
        with self._lock:  # one writer
            bucket = self._by_scope.setdefault(scope, [])  # this scope's entries
            bucket.append(_Entry(self._unit(qvec), value, time.time() + ttl))  # add
            if len(bucket) > self.max:  # bound memory
                del bucket[:len(bucket) - self.max]  # drop the oldest

    def clear(self) -> None:  # used by agent_api/routes.py (admin_cache_clear, admin_ingest); tested in test_agent_api.py
        """Drop everything (admin ingest does this as well, although the version change already isolates it)."""
        with self._lock:  # one writer
            self._by_scope.clear()  # empty

    # used by agent_api/routes.py (admin_cache_clear, admin_stats); core/bootstrap.py (ingest); scripts/doctor.py (main)
    def stats(self) -> dict:  # -> numbers for the Admin page
        """Counters for /metrics and the admin console."""
        with self._lock:  # consistent snapshot
            # hits, misses, scopes with cached answers and the similarity threshold
            return {"hits": self.hits, "misses": self.misses, "scopes": len(self._by_scope),
                    "entries": sum(len(v) for v in self._by_scope.values())}  # sizes
