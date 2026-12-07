"""agent_api/routes.py - the agent service's /v1 API: ask (plain and streaming), documents, admin.

Purpose
    Expose the K1 graph to the backend over HTTP. Only the backend calls these routes (shared secret,
    agent_api/security.py); browsers never reach them. The backend validates the user's token and sends the
    identity ("user": id, tenant, groups, clearance) with every request - so the identity here is always the
    backend's, never something a browser typed.

Outcome (all under /v1, all require X-Service-Token)
    POST /v1/ask                     {"query", "user"} -> {query_id, answer, citations, refused, cached, audit_hash}
    POST /v1/ask/stream              same, as Server-Sent Events: "step" per graph node, then "answer"
    POST /v1/documents               {"user"} -> the documents this user may read (title, department, chunks)
    POST /v1/documents/{doc_id}      {"user"} -> that document's chunks; 404 when it does not exist OR the user may
                                     not read it (same answer on purpose: no existence leak)
    POST /v1/admin/ingest            re-index DATA_DIR/corpus (incremental; "force": true rebuilds everything)
    GET  /v1/admin/audit/verify      {"chain_ok", "first_bad_seq", "entries"}
    GET  /v1/admin/audit/recent      newest audit entries (ids + hashes + denials - admin only)
    GET  /v1/admin/stats             index, graph, cache and safety counters
    POST /v1/admin/cache/clear       empty the semantic cache
    POST /v1/admin/eval              start the evaluation suites in the background
    GET  /v1/admin/eval              status of the last run and its report

Security rules
    * The response model is an allow-list: answer, citations, refusal flag, cache flag, audit hash, timings.
      Denied documents and quarantined chunks are NOT part of it - "we hid fin-004 from you" would leak that a
      restricted document exists (and its id). Those details go to the audit log and the admin routes only.
    * The semantic cache key includes the permission scope (tenant, groups, clearance, revocations) and the index
      version, so a cached answer is only ever reused for someone who could see exactly the same documents.
      Refusals are never cached. Cache hits are audited like normal answers.
    * The evaluation switches (disable_injection_scan, ...) cannot be set through this API.

Used by
    agent_api/main.py (include_router); called by backend/app/agent_client.py.

Uses
    k1/graph.py (ask_k1 state + streaming), k1/acl.py, core/cache.py, core/audit.py, core/bootstrap.py (ingest),
    core/graphrag.py (stats), core/telemetry.py (counters).

Tested by
    tests/test_agent_api.py.
"""
from __future__ import annotations  # postponed annotations

import json  # SSE payloads
import logging  # route logs
import threading  # background evaluation
import time  # evaluation timestamps
from collections import defaultdict  # documents listing

from fastapi import APIRouter, Depends, HTTPException, Query  # routing, dependencies, errors, query validation
from fastapi.responses import StreamingResponse  # SSE
from pydantic import BaseModel, Field  # request / response models

from core.audit import AuditLog, sha256  # hash-chained audit log
from core.cache import SemanticCache, scope_fingerprint  # permission-scoped semantic cache
from core.config import get_settings  # cache settings, DATA_DIR
from core.embeddings import get_embeddings  # cache key vectors
from core.telemetry import COUNTERS, incr  # counters
from core.vectorstore import get_store  # the "kb" collection
from k1.acl import User, acl_filter, can_read, revoked_docs  # identities and the policy
from k1.agents import COLLECTION  # "kb"
from k1.graph import STEP_LABELS, get_graph, initial_state, stream_k1  # the graph

from .security import require_service_token  # shared secret

# used here by _run_eval, ask, gen
log = logging.getLogger("k1.api")  # logger "k1.api"
# used by agent_api/main.py (create_app); used here by admin_cache_clear, admin_eval_start, admin_eval_status and at module level
router = APIRouter(prefix="/v1", dependencies=[Depends(require_service_token)], tags=["k1"])  # all routes: token
# used here by cache
_CACHE: SemanticCache | None = None  # created on first use (TTL from the settings)
# used here by cache
_CACHE_LOCK = threading.Lock()  # create once


# used here by _cache_lookup, _cache_put, admin_cache_clear, admin_ingest; tested in test_agent_api.py
def cache() -> SemanticCache:  # -> the one semantic cache of this process (created on first use)
    """The process-wide semantic cache."""
    global _CACHE  # module-level singleton
    with _CACHE_LOCK:  # several request threads
        if _CACHE is None:  # first use
            _CACHE = SemanticCache(ttl_s=get_settings().semantic_cache_ttl_s)  # entries expire
        return _CACHE  # shared


# =========================================================================== #
# Models                                                                      #
# =========================================================================== #
class UserIn(User):  # used here by AskRequest, UserOnly
    """The caller's identity as the backend validated it (id, tenant, groups, clearance, title)."""


class AskRequest(BaseModel):  # used here by _audit_cache_hit, _cache_lookup, ask, ask_stream
    """A question asked as a user."""

    query: str = Field(min_length=2, max_length=2000)  # bounded: no empty or huge prompts
    user: UserIn  # identity from the backend


class Citation(BaseModel):  # used here by AskResponse, _response
    """One supported sentence and the chunk that supports it."""

    doc_id: str  # e.g. "hr-002"
    chunk_id: str  # e.g. "hr-002#0"
    title: str | None = None  # document title (the user may read it - it was retrieved for them)
    claim: str  # the sentence without the citation


class AskResponse(BaseModel):  # used here by _cache_put, _response, ask and at module level
    """What the user sees. An allow-list: nothing about denied or quarantined content."""

    query_id: str  # correlates with the audit entry
    answer: str  # the answer or the refusal sentence
    citations: list[Citation]  # supported sentences
    refused: bool  # True -> answer is the refusal sentence
    cached: bool = False  # served from the semantic cache
    audit_hash: str = ""  # receipt: hash of the audit entry for this answer
    timings: dict = Field(default_factory=dict)  # per-node milliseconds (no content)


class UserOnly(BaseModel):  # used here by document, documents
    """Body of the documents routes: just the identity."""

    user: UserIn  # identity from the backend


# =========================================================================== #
# Ask                                                                         #
# =========================================================================== #
def _scope(user: User) -> str:  # used here by _cache_lookup
    """Permission scope + index version: part of every cache key."""
    # one fingerprint per permission scope + index version + revocations: answers are only reused inside it
    return scope_fingerprint(user.tenant, user.groups, user.clearance, get_store(COLLECTION).version,
                             sorted(revoked_docs()))  # revocations change visibility without a re-index


def _response(qid: str, out: dict, cached: bool = False) -> AskResponse:  # used here by ask, gen
    """Build the allow-listed response from a final graph state."""
    # only the fields the API promises (doc, passage, title, the claim it supports)
    cites = [Citation(doc_id=c["doc_id"], chunk_id=c["chunk_id"], title=c.get("title"), claim=c["claim"])
             for c in out.get("citations", [])]  # supported sentences only
    # the allow-listed response: nothing else from the graph state leaves the service
    return AskResponse(query_id=qid, answer=out.get("answer", ""), citations=cites, refused=bool(out.get("refused")),
                       # cached flag, the audit entry's hash and the per-step timings
                       cached=cached, audit_hash=out.get("audit_hash", ""), timings=out.get("timings", {}))


def _cache_lookup(req: AskRequest) -> tuple[str, list[float], dict | None]:  # used here by ask, ask_stream
    """(scope, query vector, cached response or None). The vector is reused for the cache put."""
    scope = _scope(req.user)  # who may see what, which index
    qvec = get_embeddings().embed_query(req.query)  # semantic key
    hit = cache().get(scope, qvec) if get_settings().semantic_cache else None  # within the same scope only
    return scope, qvec, hit  # lookup result


def _audit_cache_hit(qid: str, req: AskRequest, hit: dict) -> str:  # used here by ask, gen
    """A cached answer is still an answer: audit it like one (ids and hashes only)."""
    entry = AuditLog("k1").append("k1.answer.cached", {  # same stream as normal answers
        # audit ids and hashes only - never the question or answer text
        "query_id": qid, "user": req.user.id, "query_sha": sha256(req.query)[:16],
        # which cached answer was reused, and its citations (chunk ids)
        "cached_from": hit.get("query_id"), "citations": [c["chunk_id"] for c in hit.get("citations", [])],
        # the answer's hash, so the audit chain can prove what was served
        "refused": False, "answer_sha": sha256(hit.get("answer", ""))[:16],
    }, actor=req.user.id)  # actor = the user
    incr("k1.cache_hits")  # counter for /v1/admin/stats
    return entry["hash"]  # receipt


def _cache_put(scope: str, qvec: list[float], resp: AskResponse) -> None:  # used here by ask, gen
    """Cache an answer (never a refusal) for this permission scope."""
    if get_settings().semantic_cache and not resp.refused:  # refusals are never cached
        cache().put(scope, qvec, resp.model_dump(exclude={"cached", "timings"}))  # without per-request fields


# route POST /v1/ask, called by backend/app/routes.py, tested in backend/tests/conftest.py, backend/tests/test_api.py,
#   tests/test_agent_api.py
@router.post("/ask", response_model=AskResponse)  # POST /v1/ask: one question, answered in one response (the backend's /k1/ask)
def ask(req: AskRequest) -> AskResponse:  # -> AskResponse: answer, citations, refused flag, audit hash, timings
    """Answer a question as the given user (from the cache when the same scope asked nearly the same before)."""
    scope, qvec, hit = _cache_lookup(req)  # semantic cache first
    st = initial_state(req.user, req.query)  # new query id
    if hit:  # reuse
        # cache hit: the stored answer with this question's id and its own audit entry
        return AskResponse(**(hit | {"query_id": st["query_id"], "audit_hash": _audit_cache_hit(st["query_id"], req, hit)}),
                           cached=True)  # fresh query id and receipt
    out = get_graph().invoke(st, {"configurable": {"thread_id": f"k1-{st['query_id']}"}})  # run the graph
    resp = _response(st["query_id"], out)  # allow-listed response
    _cache_put(scope, qvec, resp)  # remember for this scope
    # one line per question in logs/agent.log: counts only, never the text
    log.info("ask qid=%s user=%s refused=%s citations=%d denied=%d flagged=%d", st["query_id"], req.user.id,
             resp.refused, len(resp.citations), len(out.get("denied", [])), len(out.get("flagged", [])))  # counts only
    return resp  # to the backend


def _sse(event: str, data: dict) -> str:  # used here by gen
    """One Server-Sent Events message."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"  # blank line ends the message


# route POST /v1/ask/stream, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
# POST /v1/ask/stream: the same question as Server-Sent Events (one "step" per graph node, then "answer")
@router.post("/ask/stream")
def ask_stream(req: AskRequest) -> StreamingResponse:  # -> text/event-stream relayed by the backend to the browser
    """Server-Sent Events: one "step" event per graph node (the UI shows "Searching documents you can access...",
    "Checking every citation..."), then one "answer" event with the same body as /v1/ask. Perceived latency drops
    even when total latency does not."""
    scope, qvec, hit = _cache_lookup(req)  # semantic cache first

    def gen():  # generator: yields one SSE frame at a time while the graph runs
        """Yield SSE messages while the graph runs."""
        if hit:  # cached: one step, then the answer
            qid = initial_state(req.user, req.query)["query_id"]  # new query id
            # the first and only step of a cache hit
            yield _sse("step", {"node": "cache", "label": "Found a recent answer for your permission scope"})
            # the cached answer, marked as cached, with this question's audit hash
            body = hit | {"query_id": qid, "audit_hash": _audit_cache_hit(qid, req, hit), "cached": True}
            yield _sse("answer", AskResponse(**body).model_dump())  # final event
            return  # done
        final: dict = {}  # state so far
        qid = ""  # set by the first update
        try:  # an error mid-stream must still end the stream with an event the UI understands
            for node, _delta, state in stream_k1(req.user, req.query):  # one item per finished node
                final, qid = state, state["query_id"]  # keep the latest state
                yield _sse("step", {"node": node, "label": STEP_LABELS.get(node, node)})  # progress
        except Exception:  # model down, store unreachable, ...
            log.exception("ask/stream failed qid=%s user=%s", qid, req.user.id)  # trace in logs/agent.log
            yield _sse("error", {"error": "internal_error", "query_id": qid})  # no details to the client
            return  # end the stream
        resp = _response(qid, final)  # allow-listed response
        _cache_put(scope, qvec, resp)  # remember for this scope
        yield _sse("answer", resp.model_dump())  # final event

    return StreamingResponse(gen(), media_type="text/event-stream",  # SSE
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})  # no proxy buffering


# =========================================================================== #
# Documents                                                                   #
# =========================================================================== #
# route POST /v1/documents, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
@router.post("/documents")  # POST /v1/documents: the documents this user may read (the Documents page)
def documents(body: UserOnly) -> dict:  # -> {"documents": [...]} filtered by tenant, groups, clearance and revocations
    """The documents this user may read - computed with the same acl_filter the search uses."""
    docs: dict[str, dict] = defaultdict(lambda: {"chunks": 0})  # doc_id -> summary
    for r in get_store(COLLECTION).iter_records(acl_filter(body.user)):  # visible chunks only
        m = r.metadata  # chunk metadata
        d = docs[m.get("doc_id")]  # summary row
        # title, department and access metadata of one document (no text)
        d.update({"doc_id": m.get("doc_id"), "title": m.get("title"), "department": m.get("department"),
                  "sensitivity": m.get("sensitivity"), "source": m.get("source")})  # same for every chunk
        d["chunks"] += 1  # count chunks
    rows = sorted(docs.values(), key=lambda d: (d["department"] or "", d["doc_id"] or ""))  # stable order
    return {"documents": rows, "count": len(rows)}  # nothing about hidden documents


# route POST /v1/documents/{doc_id}, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
@router.post("/documents/{doc_id}")  # POST /v1/documents/{doc_id}: one document's passages, if this user may read it
# -> the passages; 404 when hidden or missing (the same answer for both, so nothing leaks)
def document(doc_id: str, body: UserOnly) -> dict:
    """One document's chunks for a citation click. 404 for both "does not exist" and "not allowed"."""
    flt = {"$and": [acl_filter(body.user), {"doc_id": doc_id}]}  # the user's filter + this document
    recs = sorted(get_store(COLLECTION).iter_records(flt), key=lambda r: r.metadata.get("chunk_index", 0))  # in order
    recs = [r for r in recs if can_read(body.user, r.metadata)[0]]  # the second check here too
    if not recs:  # missing or not visible: the same answer either way
        raise HTTPException(404, "document not found")  # no existence leak
    m = recs[0].metadata  # document metadata
    return {"doc_id": doc_id, "title": m.get("title"), "department": m.get("department"),  # what the reader shows above the text
            "sensitivity": m.get("sensitivity"), "source": m.get("source"),  # sensitivity label and source file
            "chunks": [{"chunk_id": r.id, "text": r.text} for r in recs]}  # the text the citations point to


# =========================================================================== #
# Admin (the backend allows these for the Admin role only)                    #
# =========================================================================== #
class IngestRequest(BaseModel):  # used here by admin_ingest
    """Body of /v1/admin/ingest."""

    force: bool = False  # rebuild everything (needed after changing the embedding model)


# route POST /v1/admin/ingest, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
@router.post("/admin/ingest")  # POST /v1/admin/ingest: re-index changed documents (or everything with force)
def admin_ingest(req: IngestRequest | None = None) -> dict:  # -> what was indexed, skipped and removed
    """Re-index DATA_DIR/corpus (incremental: unchanged documents are skipped) and rebuild the graph."""
    from core.bootstrap import ingest  # chunk -> embed -> upsert (+ graph)

    stats = ingest(force=bool(req and req.force))  # may take a while with a real embedding model
    cache().clear()  # belt and braces: the index version changed anyway
    return {"stats": stats, "index_version": get_store(COLLECTION).version}  # summary


# route GET /v1/admin/audit/verify, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
@router.get("/admin/audit/verify")  # GET /v1/admin/audit/verify: recompute the hash chain
def admin_verify() -> dict:  # -> {"ok": true/false, "broken_at": index of the first bad entry}
    """Recompute the hash chain; the first entry whose hash does not match tells where tampering started."""
    ok, bad = AuditLog("k1").verify()  # walk the chain
    return {"chain_ok": ok, "first_bad_seq": bad, "entries": sum(1 for _ in AuditLog("k1").entries())}  # result


# route GET /v1/admin/audit/recent, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
@router.get("/admin/audit/recent")  # GET /v1/admin/audit/recent: the newest audit entries (ids and hashes only)
def admin_recent(n: int = Query(20, ge=1, le=200)) -> dict:  # -> {"entries": [...]} newest first, at most 200
    """Newest audit entries first (ids, hashes, denials, injection findings - never raw questions or answers)."""
    return {"entries": AuditLog("k1").tail(n)}  # newest first


# route GET /v1/admin/stats, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
@router.get("/admin/stats")  # GET /v1/admin/stats: numbers for the Admin page
def admin_stats() -> dict:  # -> index, knowledge graph, cache and safety counters
    """Index, graph, cache and safety counters for the admin page."""
    from core.graphrag import KnowledgeGraph  # graph statistics

    store = get_store(COLLECTION)  # the index
    docs = {r.metadata.get("doc_id") for r in store.iter_records()}  # distinct documents
    s = get_settings()  # configuration
    graph = KnowledgeGraph.load(COLLECTION).stats() if s.graphrag else {}  # nodes, edges, communities
    # index size: passages, documents, version, embeddings that built it
    return {"index": {"collection": COLLECTION, "chunks": store.count(), "documents": len(docs),
                      # the store's fingerprint tells which embeddings built it
                      "version": store.version, "fingerprint": getattr(store, "stored_fingerprint", None)},
            "graph": graph, "cache": cache().stats() | {"enabled": s.semantic_cache},  # graph statistics and cache counters
            "safety": {"post_filter_denials": COUNTERS.get("k1.post_filter_denials", 0),  # must stay 0
                       "cache_hits": COUNTERS.get("k1.cache_hits", 0)},  # answers served from the cache since start
            "revoked_docs": sorted(revoked_docs()), "config": s.describe()}  # plus the active setup


# route POST /v1/admin/cache/clear, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
@router.post("/admin/cache/clear")  # POST /v1/admin/cache/clear: forget every cached answer
def admin_cache_clear() -> dict:  # -> how many entries were dropped
    """Empty the semantic cache."""
    n = cache().stats().get("entries", 0)  # how many entries there were
    cache().clear()  # drop them
    return {"cleared": n}  # count


# used here by _run_eval, admin_eval_start, admin_eval_status
_EVAL: dict = {"running": False}  # status of the background evaluation run
# used here by admin_eval_start
_EVAL_LOCK = threading.Lock()  # one run at a time


def _run_eval() -> None:  # used here by admin_eval_start
    """Background thread: run the suites, keep the report or the error."""
    from k1.evaluate import evaluate  # imported here: only needed for this route

    try:  # a model error must not kill the thread silently
        report = evaluate(verbose=True)  # all suites
        _EVAL.update(running=False, finished_at=time.time(), report=report, error=None)  # success
    except Exception as exc:  # model down, ...
        log.exception("evaluation failed")  # trace in logs/agent.log
        _EVAL.update(running=False, finished_at=time.time(), error=f"{type(exc).__name__}: {exc}")  # failure


# route POST /v1/admin/eval, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
# POST /v1/admin/eval: start the evaluation suites in a background thread (202 = accepted)
@router.post("/admin/eval", status_code=202)
def admin_eval_start() -> dict:  # -> {"started": true} or the run that is already going
    """Start the evaluation suites in the background (offline: about a second; a local model: minutes)."""
    with _EVAL_LOCK:  # one run at a time
        if _EVAL.get("running"):  # already running
            raise HTTPException(409, "an evaluation is already running")  # try again later
        _EVAL.update(running=True, started_at=time.time(), finished_at=None, error=None)  # mark as running
    threading.Thread(target=_run_eval, name="k1-eval", daemon=True).start()  # run
    return {"started": True}  # poll GET /v1/admin/eval


# route GET /v1/admin/eval, called by backend/app/routes.py, tested in backend/tests/conftest.py, tests/test_agent_api.py
@router.get("/admin/eval")  # GET /v1/admin/eval: progress and the last report (the Admin page polls it)
def admin_eval_status() -> dict:  # -> {"running": ..., "report": {...}}
    """Status of the background run; the last report (from this run or DATA_DIR/eval/k1_report.json)."""
    out = {k: v for k, v in _EVAL.items() if k != "report"}  # status fields
    report = _EVAL.get("report")  # this process's last report
    if report is None:  # none yet: maybe a CLI run wrote one
        p = get_settings().data_dir / "eval" / "k1_report.json"  # written by python -m k1.evaluate
        if p.exists():  # found
            try:  # the file may be half-written right now
                report = json.loads(p.read_text(encoding="utf-8"))  # last report
            except (OSError, ValueError):  # unreadable
                report = None  # none
    return out | {"report": report}  # status + report
