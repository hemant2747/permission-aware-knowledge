"""tests/conftest.py - backend test setup: pinned settings and an in-process fake agent service.

Purpose
    The backend's job is authentication, roles and forwarding. These tests check exactly that, without the AI
    service: the agent is replaced by a small FastAPI app (FAKE_AGENT) reached through httpx.ASGITransport.
    The fake records what it received, so tests can assert that the backend sent the service token, the
    request id and the caller's identity (tenant, groups, clearance) taken from the token - never from the body.

    Settings are pinned at IMPORT time (before app.main is imported) so the repo's shared .env never leaks in.

Outcome
    FAKE_AGENT, CALLS (list of received requests) and an autouse fixture that resets them and wires the transport
    for every test.

Used by
    pytest (tests/test_api.py).

Uses
    app/agent_client.py (use_transport), app/config.py (get_settings cache).
"""
import os  # environment variables

os.environ.update({  # real env vars win over .env
    "ENV": "local", "AUTH_MODE": "dev", "JWT_SECRET": "test-secret-at-least-32-bytes-long!!",  # dev tokens
    "AGENT_URL": "http://agent.test", "AGENT_SERVICE_TOKEN": "test-service-token", "LOG_LEVEL": "WARNING",  # agent
    "FOLDER_CHECK_SECONDS": "0",  # no background data check unless a test starts one (requests still check)
    "RATE_LIMIT_PER_MINUTE": "30",  # the default; one test lowers it
})

import json  # noqa: E402  SSE payloads

import httpx  # noqa: E402  ASGI transport
import pytest  # noqa: E402  fixtures
from fastapi import FastAPI, Header, HTTPException, Request  # noqa: E402  the fake agent
from fastapi.responses import StreamingResponse  # noqa: E402  SSE from the fake agent

# used here by _eval_start, _record, fake_agent
CALLS: list[dict] = []  # every request the fake agent received
# used here by _ask, _ask_stream, _boom and at module level
FAKE_AGENT = FastAPI()  # stands in for the agent service (ai/agent_api)


@FAKE_AGENT.middleware("http")  # records every request the backend makes, so tests can check what was sent
# -> the fake route's response; the request (path, headers, body, query) is kept in SENT
async def _record(request: Request, call_next):
    """Record method, path, headers and body of every call."""
    body = await request.body()  # raw body
    CALLS.append({"method": request.method, "path": request.url.path, "headers": dict(request.headers),  # one entry
                  # what the backend sent: body text and query parameters
                  "body": body.decode() if body else "", "query": dict(request.query_params)})
    return await call_next(request)  # handle it


def _auth(token: str | None) -> None:  # used here by _ask, _ask_stream, _clear, _document
    """The real agent rejects calls without the shared secret; so does the fake."""
    if token != "test-service-token":  # wrong or missing
        raise HTTPException(401, "invalid or missing X-Service-Token")  # same as agent_api/security.py


def _answer(body: dict) -> dict:  # used here by _ask, gen
    """Like the real agent: the finance leadership sees the Falcon number, everyone else gets the refusal."""
    user = body["user"]  # identity sent by the backend
    allowed = "finance-leadership" in user["groups"] and user["clearance"] >= 3  # fin-004's ACL
    if allowed:  # cited answer
        # the CFO-style answer: cited, not refused
        return {"query_id": "q1", "answer": "The board approved 310 million EUR [fin-004#0].", "refused": False,
                # one citation to the Falcon memo
                "citations": [{"doc_id": "fin-004", "chunk_id": "fin-004#0", "title": "Falcon", "claim": "310m"}],
                "cached": False, "audit_hash": "h" * 64, "timings": {}}  # not cached, a dummy audit hash, no timings
    # everyone else: the fixed refusal
    return {"query_id": "q2", "answer": "I don't have enough information in the documents you can access to answer that.",
            "refused": True, "citations": [], "cached": False, "audit_hash": "g" * 64, "timings": {}}  # refusal


# route POST /v1/ask, called by backend/app/routes.py, tested in backend/tests/test_api.py, tests/test_agent_api.py
@FAKE_AGENT.post("/v1/ask")
# fake POST /v1/ask: checks the service token, answers by the user in the body
async def _ask(request: Request, x_service_token: str | None = Header(None)):
    """Answer depending on the identity the backend sent."""
    _auth(x_service_token)  # shared secret
    return _answer(await request.json())  # cited answer or refusal


# route POST /v1/ask/stream, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.post("/v1/ask/stream")
# fake POST /v1/ask/stream: two steps, then the answer
async def _ask_stream(request: Request, x_service_token: str | None = Header(None)):
    """Two step events, then the answer (Server-Sent Events)."""
    _auth(x_service_token)  # shared secret
    body = await request.json()  # question + identity

    async def gen():  # the normal stream
        for node in ("router", "acl_recheck"):  # two steps
            yield f"event: step\ndata: {json.dumps({'node': node, 'label': node})}\n\n".encode()  # progress
        yield f"event: answer\ndata: {json.dumps(_answer(body))}\n\n".encode()  # final

    return StreamingResponse(gen(), media_type="text/event-stream")  # SSE


# route POST /v1/documents, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.post("/v1/documents")
async def _documents(request: Request, x_service_token: str | None = Header(None)):  # fake POST /v1/documents: a short list
    """The caller's documents."""
    _auth(x_service_token)  # shared secret
    groups = (await request.json())["user"]["groups"]  # identity
    docs = [{"doc_id": "hr-001"}] + ([{"doc_id": "fin-004"}] if "finance-leadership" in groups else [])  # filtered
    return {"documents": docs, "count": len(docs)}  # list


# route POST /v1/documents/{doc_id}, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.post("/v1/documents/{doc_id}")
# fake POST /v1/documents/{id}: 404 unless allowed
async def _document(doc_id: str, request: Request, x_service_token: str | None = Header(None)):
    """404 when missing or not allowed (same answer)."""
    _auth(x_service_token)  # shared secret
    groups = (await request.json())["user"]["groups"]  # identity
    if doc_id == "hr-001" or (doc_id == "fin-004" and "finance-leadership" in groups):  # visible
        return {"doc_id": doc_id, "chunks": [{"chunk_id": f"{doc_id}#0", "text": "..."}]}  # the document
    raise HTTPException(404, "document not found")  # missing or hidden


# route GET /v1/admin/stats, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.get("/v1/admin/stats")
async def _stats(x_service_token: str | None = Header(None)):  # fake GET /v1/admin/stats
    """Admin statistics."""
    _auth(x_service_token)  # shared secret
    return {"index": {"chunks": 39}, "safety": {"post_filter_denials": 0}}  # summary


# route GET /v1/admin/audit/verify, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.get("/v1/admin/audit/verify")
async def _verify(x_service_token: str | None = Header(None)):  # fake GET /v1/admin/audit/verify
    """Audit chain check."""
    _auth(x_service_token)  # shared secret
    return {"chain_ok": True, "first_bad_seq": None, "entries": 3}  # intact


# route GET /v1/admin/audit/recent, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.get("/v1/admin/audit/recent")
async def _recent(n: int = 20, x_service_token: str | None = Header(None)):  # fake GET /v1/admin/audit/recent
    """Newest audit entries."""
    _auth(x_service_token)  # shared secret
    return {"entries": [{"seq": i} for i in range(n, 0, -1)]}  # newest first


# route POST /v1/admin/ingest, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.post("/v1/admin/ingest")
async def _ingest(request: Request, x_service_token: str | None = Header(None)):  # fake POST /v1/admin/ingest
    """Re-index (echo the force flag)."""
    _auth(x_service_token)  # shared secret
    return {"stats": {"force": (await request.json())["force"]}, "index_version": 2}  # summary


# route POST /v1/admin/cache/clear, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.post("/v1/admin/cache/clear")
async def _clear(x_service_token: str | None = Header(None)):  # fake POST /v1/admin/cache/clear
    """Empty the cache."""
    _auth(x_service_token)  # shared secret
    return {"cleared": 1}  # count


# route POST /v1/admin/eval, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.post("/v1/admin/eval", status_code=202)
async def _eval_start(x_service_token: str | None = Header(None)):  # fake POST /v1/admin/eval
    """Start an evaluation; a second start while running -> 409."""
    _auth(x_service_token)  # shared secret
    if any(c["path"] == "/v1/admin/eval" and c["method"] == "POST" for c in CALLS[:-1]):  # already started
        raise HTTPException(409, "an evaluation is already running")  # like the real agent
    return {"started": True}  # accepted


# route GET /v1/admin/eval, called by backend/app/routes.py, tested in tests/test_agent_api.py
@FAKE_AGENT.get("/v1/admin/eval")
async def _eval_status(x_service_token: str | None = Header(None)):  # fake GET /v1/admin/eval
    """Evaluation status."""
    _auth(x_service_token)  # shared secret
    return {"running": False, "report": {"gates": {"passed": True}}}  # finished


# route GET /v1/boom, tested in backend/tests/test_api.py
@FAKE_AGENT.get("/v1/boom")
async def _boom():  # a route that crashes: the backend must answer 500 without a stack trace
    """Simulate an agent crash."""
    raise HTTPException(500, "boom")  # 5xx from the agent


# route GET /ready, called by agent_api/main.py, backend/app/main.py, components/SystemStatus.tsx, tested in
#   backend/tests/test_api.py, e2e/recreate.py, e2e/smoke.py
@FAKE_AGENT.get("/ready")
async def _ready():  # fake GET /ready
    """The agent is ready."""
    return {"ready": True, "checks": {"kb_chunks": 39}}  # readiness


# route GET /metrics, called by agent_api/main.py, backend/app/main.py, components/SystemStatus.tsx, tested in
#   tests/test_agent_api.py
@FAKE_AGENT.get("/metrics")
async def _metrics(x_service_token: str | None = Header(None)):  # fake GET /metrics
    """Agent metrics."""
    _auth(x_service_token)  # shared secret
    return {"latency": {}, "counters": {"http.200": 1}}  # metrics


@pytest.fixture(autouse=True)  # every test
def fake_agent():  # fixture: the backend talks to the fake agent above (in memory, no network)
    """Fresh fake-agent state and the backend wired to it."""
    from app import agent_client  # the client to rewire
    from app.auth import reset_rate_limits  # per-user question windows
    from app.config import get_settings  # settings cache

    get_settings.cache_clear()  # re-read the pinned env
    reset_rate_limits()  # every test starts with a full allowance
    CALLS.clear()  # no calls yet
    agent_client.use_transport(httpx.ASGITransport(app=FAKE_AGENT))  # route agent calls in-process
    yield FAKE_AGENT  # run the test
    agent_client.use_transport(None)  # back to the network
