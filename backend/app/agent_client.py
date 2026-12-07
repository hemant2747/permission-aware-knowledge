"""app/agent_client.py - the backend's HTTP client for the AI agent service.

Purpose
    The backend never imports the agents; it calls the agent service (ai/, agent_api/) over HTTP. This module
    is the single place that knows how:
      * base URL AGENT_URL, shared secret AGENT_SERVICE_TOKEN in X-Service-Token;
      * the request id travels with the call (x-request-id), so one id links logs/backend.log and logs/agent.log;
      * errors are translated for the backend's callers:
            agent answered 4xx            -> same status and detail (404 unknown document, 409 evaluation running, 422)
            agent answered 5xx            -> 502 "agent service error"
            agent not reachable           -> 503 "agent service unavailable" (is it running? see logs/agent.log)
            agent too slow (> AGENT_TIMEOUT_S) -> 504
    One httpx.AsyncClient is reused for all calls (connection pooling). Streaming answers (SSE) are passed through
    chunk by chunk: open_stream() checks the agent's status BEFORE the backend starts its own response (so errors
    still become proper status codes), relay() forwards the bytes and turns a connection lost mid-stream into a
    final "error" event the browser understands.

Outcome
    await call(method, path, rid, json=..., params=...) -> parsed JSON body, or HTTPException as above
    await open_stream(method, path, rid, json=...)    -> open streaming response, or HTTPException as above
    relay(response, rid)                               -> async iterator of the SSE bytes (closes the response)
    await probe(path) -> (status_code, body) without raising (readiness checks)
    use_transport(transport) -> tests swap the network for an in-process fake agent

Used by
    app/routes.py (/k1 routes), app/main.py (/ready, /metrics, shutdown).

Uses
    app/config.py (AGENT_URL, AGENT_SERVICE_TOKEN, AGENT_TIMEOUT_S), httpx.

Tested by
    tests/test_api.py (fake agent over httpx.ASGITransport).
"""
from __future__ import annotations  # postponed annotations

import json  # the final "error" event of a broken stream
import logging  # error logs
from collections.abc import AsyncIterator  # relay() type

import httpx  # async HTTP client
from fastapi import HTTPException  # errors for the routes

from .config import get_settings  # agent URL, token, timeout

# used here by _raise_for, call, open_stream, relay
log = logging.getLogger("agent_client")  # logger "agent_client"
# used here by _get_client, close, use_transport
_client: httpx.AsyncClient | None = None  # shared client (created on first call)
# used here by _get_client, use_transport
_transport: httpx.AsyncBaseTransport | None = None  # None = real network; tests set an ASGI transport


def use_transport(transport: httpx.AsyncBaseTransport | None) -> None:  # tested in backend/conftest.py, backend/test_api.py
    """Route agent calls through `transport` (tests) or back to the network (None)."""
    global _transport, _client  # module-level state
    _transport, _client = transport, None  # the next call builds a client with it


def _get_client() -> httpx.AsyncClient:  # used here by call, open_stream, probe
    """The shared client, created with the current settings."""
    global _client  # module-level singleton
    if _client is None:  # first call (or after use_transport)
        s = get_settings()  # agent URL, token, timeout
        _client = httpx.AsyncClient(base_url=s.agent_url, timeout=s.agent_timeout_s, transport=_transport,  # pooled client
                                    headers={"X-Service-Token": s.agent_service_token})  # sent on every call
    return _client  # shared client


async def close() -> None:  # used by backend/app/main.py (lifespan)
    """Close the shared client (app shutdown)."""
    global _client  # module-level singleton
    if _client is not None:  # only if it was created
        await _client.aclose()  # release connections
        _client = None  # rebuilt on next use


def _raise_for(r: httpx.Response, rid: str, method: str, path: str, body: bytes) -> None:  # used here by call, open_stream
    """Translate an agent error status into the HTTPException the backend's caller should see."""
    if r.status_code >= 500:  # the agent failed; its log has the trace (same rid)
        log.error("rid=%s agent error %s %s -> %s", rid, method, path, r.status_code)  # note it
        raise HTTPException(502, f"agent service error (request id {rid})")  # bad gateway
    if r.status_code == 401:  # the agent rejected OUR service token: a configuration problem, not the user's
        # 401 from the agent: the two services were started with different tokens
        log.error("rid=%s agent rejected the service token - AGENT_SERVICE_TOKEN differs between services", rid)
        raise HTTPException(502, "backend and agent service tokens do not match (check .env)")  # not a user 401
    detail = body.decode(errors="replace")  # plain text by default
    if r.headers.get("content-type", "").startswith("application/json"):  # FastAPI puts the reason in "detail"
        try:  # a broken body must not hide the status
            detail = json.loads(body).get("detail", detail)  # the agent's reason
        except (ValueError, AttributeError):  # not a JSON object
            pass  # keep the text
    raise HTTPException(r.status_code, detail)  # 404, 409, 422 ...


# used by backend/app/main.py (metrics); backend/app/routes.py (admin_cache_clear, admin_eval_start, admin_eval_status); tested in
#   backend/test_api.py
async def call(method: str, path: str, rid: str, **kw) -> dict:
    """Call the agent service and return its JSON, or raise an HTTPException the frontend can show."""
    try:  # network errors become 503/504
        r = await _get_client().request(method, path, headers={"x-request-id": rid}, **kw)  # one agent call
    except httpx.TimeoutException:  # slower than AGENT_TIMEOUT_S
        log.warning("rid=%s agent timeout %s %s", rid, method, path)  # note it in logs/backend.log
        raise HTTPException(504, "agent service timed out") from None  # gateway timeout
    except httpx.TransportError as exc:  # connection refused, DNS, reset...
        log.error("rid=%s agent unreachable %s %s: %s", rid, method, path, exc)  # note it
        raise HTTPException(503, "agent service unavailable - is it running? see logs/agent.log") from None  # service unavailable
    if r.status_code >= 400:  # the agent refused or failed
        _raise_for(r, rid, method, path, r.content)  # raises
    return r.json()  # success


async def open_stream(method: str, path: str, rid: str, **kw) -> httpx.Response:  # used by backend/app/routes.py (ask_stream)
    """Start a streaming call; the status is checked before the caller starts its own response."""
    client = _get_client()  # shared client
    req = client.build_request(method, path, headers={"x-request-id": rid}, **kw)  # the request
    try:  # network errors become 503/504
        r = await client.send(req, stream=True)  # headers only; the body arrives later
    except httpx.TimeoutException:  # slower than AGENT_TIMEOUT_S to even start
        log.warning("rid=%s agent timeout %s %s", rid, method, path)  # note it
        raise HTTPException(504, "agent service timed out") from None  # gateway timeout
    except httpx.TransportError as exc:  # connection refused, DNS, reset...
        log.error("rid=%s agent unreachable %s %s: %s", rid, method, path, exc)  # note it
        # the agent is not reachable: the browser gets a 503 with where to look
        raise HTTPException(503, "agent service unavailable - is it running? see logs/agent.log") from None
    if r.status_code >= 400:  # refused before streaming anything
        body = await r.aread()  # the error body
        await r.aclose()  # release the connection
        _raise_for(r, rid, method, path, body)  # raises
    return r  # open stream


async def relay(r: httpx.Response, rid: str) -> AsyncIterator[bytes]:  # used by backend/app/routes.py (ask_stream)
    """Forward the agent's SSE bytes as they arrive; always close the agent response."""
    try:  # the agent may die or time out mid-stream
        async for chunk in r.aiter_raw():  # bytes as the agent flushes them
            yield chunk  # to the browser
    except Exception as exc:  # lost mid-stream (network: httpx.RemoteProtocolError / ReadTimeout; tests: anything)
        log.error("rid=%s agent stream broke: %s: %s", rid, type(exc).__name__, exc)  # note it
        # the stream broke mid-way: the browser gets an "error" event instead of a hanging request
        yield f"event: error\ndata: {json.dumps({'error': 'agent_stream_broken', 'request_id': rid})}\n\n".encode()
    finally:  # also when the browser disconnects
        await r.aclose()  # release the connection


async def probe(path: str) -> tuple[int, dict]:  # used by backend/app/main.py (ready)
    """GET an agent path without raising (status 0 = unreachable)."""
    try:  # readiness must not fail the request
        r = await _get_client().get(path)  # e.g. /ready
        return r.status_code, r.json()  # status + body
    except Exception as exc:  # unreachable or not JSON
        return 0, {"error": f"{type(exc).__name__}: {exc}"}  # 0 = could not reach it
