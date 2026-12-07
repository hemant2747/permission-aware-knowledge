"""app/routes.py - the public /k1 API: who is asking, what they may do, then forward to the agent service.

Purpose
    The frontend calls these routes (through its /api proxy). Each route validates the caller's token
    (app/auth.py), checks the role where needed, and forwards the work to the agent service
    (app/agent_client.py) together with the caller's identity (tenant, groups, clearance) TAKEN FROM THE TOKEN.
    The request bodies have no identity fields at all, so nobody can ask "as" someone else.

Outcome (all under /k1)
    POST /k1/ask                      any (rate-limited) -> {query_id, answer, citations, refused, cached, audit_hash}
    POST /k1/ask/stream               any (rate-limited) -> Server-Sent Events: "step" per graph node, then "answer"
    GET  /k1/documents                any    -> the documents the caller may read
    GET  /k1/documents/{doc_id}       any    -> that document's chunks; 404 when missing OR not allowed (no existence leak)
    POST /k1/admin/ingest             admin  -> re-index the corpus ({"force": true} rebuilds everything)
    GET  /k1/admin/audit/verify       admin  -> {"chain_ok", "first_bad_seq", "entries"}
    GET  /k1/admin/audit/recent?n=    admin  -> newest audit entries (ids, hashes, denials, injection findings)
    GET  /k1/admin/stats              admin  -> index, graph, cache and safety counters
    POST /k1/admin/cache/clear        admin  -> empty the semantic cache
    POST /k1/admin/eval               admin  -> start the evaluation suites;  GET /k1/admin/eval -> status + report

Security rules enforced here
    * identity (tenant, groups, clearance) comes only from the validated token - Principal.identity()
    * admin routes need the "Admin" role (require_admin); everything else just a valid token
    * questions are rate-limited per user (RATE_LIMIT_PER_MINUTE) - they are expensive and what a prober repeats
    * input is validated here too (length limits), so bad requests never reach the agent

Used by
    app/main.py (include_router), tests/test_api.py.

Uses
    app/auth.py (Principal, get_principal, require_admin, rate_limit), app/agent_client.py (call, stream), FastAPI.
"""
from __future__ import annotations  # postponed annotations

from fastapi import APIRouter, Depends, Query, Request  # routing, dependencies, query validation, request
from fastapi.responses import StreamingResponse  # SSE pass-through
from pydantic import BaseModel, Field  # request bodies

from . import agent_client  # calls to the agent service
from .auth import Principal, get_principal, rate_limit, require_admin  # who is calling, and what they may do

# used by backend/app/main.py (create_app); used here by admin_cache_clear, admin_eval_start, admin_eval_status and at module
#   level
router = APIRouter(prefix="/k1", tags=["K1 knowledge assistant"])  # all routes below start with /k1


class AskRequest(BaseModel):  # used here by ask, ask_stream
    """Body of POST /k1/ask. There is deliberately no user / tenant / groups field."""

    query: str = Field(min_length=2, max_length=2000)  # bounded question


class IngestRequest(BaseModel):  # used here by admin_ingest
    """Body of POST /k1/admin/ingest."""

    force: bool = False  # rebuild everything (after changing the embedding model)


def _rid(request: Request) -> str:  # used here by admin_cache_clear, admin_eval_start, admin_eval_status, admin_ingest
    """The request id set by the middleware in app/main.py."""
    return request.state.rid  # same id in backend and agent logs


# route POST /k1/ask, tested in backend/tests/test_api.py, e2e/recreate.py, e2e/smoke.py
@router.post("/ask")
# -> the agent's answer; the scope sent with it comes from the token, never from the body; rate-limited
async def ask(req: AskRequest, request: Request, p: Principal = Depends(rate_limit)) -> dict:
    """Answer a question with the documents the caller may read."""
    body = {"query": req.query, "user": p.identity()}  # identity from the token
    return await agent_client.call("POST", "/v1/ask", _rid(request), json=body)  # forward


# route POST /k1/ask/stream, called by lib/stream.ts, tested in backend/tests/test_api.py, e2e/smoke.py
@router.post("/ask/stream")
# -> the agent's event stream relayed byte for byte (steps, then the answer)
async def ask_stream(req: AskRequest, request: Request, p: Principal = Depends(rate_limit)) -> StreamingResponse:
    """The same as /k1/ask, streamed as Server-Sent Events (one "step" per graph node, then "answer")."""
    body = {"query": req.query, "user": p.identity()}  # identity from the token
    resp = await agent_client.open_stream("POST", "/v1/ask/stream", _rid(request), json=body)  # errors raise here
    return StreamingResponse(agent_client.relay(resp, _rid(request)), media_type="text/event-stream",  # pass through
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})  # no proxy buffering


# route GET /k1/documents, called by components/AskDesk.tsx, components/DocumentRegister.tsx, lib/api.ts, tested in
#   backend/tests/test_api.py, e2e/smoke.py
@router.get("/documents")
async def documents(request: Request, p: Principal = Depends(get_principal)) -> dict:  # -> the documents this user may read
    """The documents the caller may read (computed by the agent with the same filter the search uses)."""
    return await agent_client.call("POST", "/v1/documents", _rid(request), json={"user": p.identity()})  # forward


# route GET /k1/documents/{doc_id}, called by components/DocumentReader.tsx, tested in backend/tests/test_api.py, e2e/smoke.py
@router.get("/documents/{doc_id}")
# -> one document's passages, or 404 (hidden and missing look the same)
async def document(doc_id: str, request: Request, p: Principal = Depends(get_principal)) -> dict:
    """One document's chunks (for a citation click). 404 when it does not exist or the caller may not read it."""
    # forward (404 passes through)
    return await agent_client.call("POST", f"/v1/documents/{doc_id}", _rid(request), json={"user": p.identity()})


# route POST /k1/admin/ingest, called by components/AdminConsole.tsx, tested in backend/tests/test_api.py
@router.post("/admin/ingest")
# admins only: -> what was re-indexed
async def admin_ingest(request: Request, body: IngestRequest | None = None, p: Principal = Depends(require_admin)) -> dict:
    """Re-index the corpus (incremental unless force)."""
    payload = (body or IngestRequest()).model_dump()  # {"force": false} by default
    return await agent_client.call("POST", "/v1/admin/ingest", _rid(request), json=payload)  # forward


# route GET /k1/admin/audit/verify, called by components/AdminConsole.tsx, tested in backend/tests/test_api.py, e2e/smoke.py
@router.get("/admin/audit/verify")
# admins only: -> whether the audit chain is intact
async def admin_verify(request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Recompute the audit hash chain."""
    return await agent_client.call("GET", "/v1/admin/audit/verify", _rid(request))  # forward


# route GET /k1/admin/audit/recent, called by components/AdminConsole.tsx, tested in backend/tests/test_api.py
@router.get("/admin/audit/recent")
# admins only: -> the newest audit entries
async def admin_recent(request: Request, n: int = Query(20, ge=1, le=200), p: Principal = Depends(require_admin)) -> dict:
    """Newest audit entries first."""
    return await agent_client.call("GET", "/v1/admin/audit/recent", _rid(request), params={"n": n})  # forward


# route GET /k1/admin/stats, called by components/AdminConsole.tsx, tested in backend/tests/test_api.py, e2e/smoke.py
@router.get("/admin/stats")
# admins only: -> index, graph, cache and safety numbers
async def admin_stats(request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Index, graph, cache and safety counters."""
    return await agent_client.call("GET", "/v1/admin/stats", _rid(request))  # forward


# route POST /k1/admin/cache/clear, called by components/AdminConsole.tsx, tested in backend/tests/test_api.py
@router.post("/admin/cache/clear")
# admins only: -> how many cached answers were dropped
async def admin_cache_clear(request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Empty the semantic cache."""
    return await agent_client.call("POST", "/v1/admin/cache/clear", _rid(request))  # forward


# route POST /k1/admin/eval, called by components/AdminConsole.tsx, tested in backend/tests/test_api.py
@router.post("/admin/eval", status_code=202)
# admins only: -> the evaluation run started (202)
async def admin_eval_start(request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Start the evaluation suites in the background (409 while one is running)."""
    return await agent_client.call("POST", "/v1/admin/eval", _rid(request))  # forward


# route GET /k1/admin/eval, called by components/AdminConsole.tsx, tested in backend/tests/test_api.py
@router.get("/admin/eval")
# admins only: -> evaluation progress and the last report
async def admin_eval_status(request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Status of the last evaluation run and its report."""
    return await agent_client.call("GET", "/v1/admin/eval", _rid(request))  # forward
