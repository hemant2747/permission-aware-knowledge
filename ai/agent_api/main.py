"""agent_api/main.py - the AI agent service (FastAPI app) that runs the K1 LangGraph agents.

Purpose
    The ai/ folder is its own service. It owns everything AI: the K1 graph, the LLM, the embeddings, the vector
    store, the knowledge graph, the semantic cache, the checkpointer and the audit log. The backend (backend/)
    calls it over HTTP; the frontend never does.

        frontend (Next.js :3010) -> backend (FastAPI :8010, users + auth) -> agent service (FastAPI :8110)

    Cross-cutting concerns live here: request ids (the backend passes its x-request-id, so one id can be
    followed through logs/frontend.log, logs/backend.log and logs/agent.log), access logs, an error safety
    net that never leaks stack traces, health/readiness probes and metrics - and keeping ai/data/ complete:
    it is checked before every request and every FOLDER_CHECK_SECONDS, and recreated if it was deleted
    (agent_api/datawatch.py).

Outcome
    `python -m agent_api` (see agent_api/__main__.py) serves on AGENT_HOST:AGENT_PORT (127.0.0.1:8110):
        /docs        interactive API documentation
        /v1/...      agent routes (agent_api/routes.py) - X-Service-Token required
        /health      liveness: the process is up
        /ready       readiness: index present and built with the current embeddings (+ graph); active backends
        /metrics     per-node latency percentiles and counters - X-Service-Token required

Used by
    agent_api/__main__.py (uvicorn), tests/test_agent_api.py, ai/Dockerfile.

Uses
    core/config.py, core/logs.py, core/telemetry.py, core/vectorstore (readiness), agent_api/routes.py,
    agent_api/security.py, agent_api/datawatch.py.
"""
from __future__ import annotations  # postponed annotations

import logging  # access and error logs
import time  # request duration
import uuid  # request ids
from contextlib import asynccontextmanager  # start-up hook

from fastapi import Depends, FastAPI, Request  # app, dependencies, request object
from fastapi.responses import JSONResponse  # explicit status codes
from starlette.concurrency import run_in_threadpool  # run a blocking repair off the event loop

from core.config import get_settings  # log level, backend description
from core.logs import setup_logging  # one log format
from core.telemetry import COUNTERS, incr, latency_summary, setup_tracing  # metrics and tracing
from core.vectorstore import get_store  # readiness check of the "kb" collection

from . import datawatch  # recreate ai/data/ while running
from .security import require_service_token  # shared secret for /metrics

# used here by create_app, lifespan, request_context
log = logging.getLogger("api")  # logger "api"


# used here by create_app
@asynccontextmanager  # start-up / shutdown hook that FastAPI runs around the service's lifetime
# runs once: before the first request (data + index) and after the last (stop the background check)
async def lifespan(app: FastAPI):
    """Start-up: recreate ai/data/ if needed (seed files, index, graph), compile the K1 graph once, and start the
    background check of ai/data/. Shutdown: stop that check."""
    from core.bootstrap import ensure_ready  # seed data/ + index
    from k1.graph import get_graph  # imported here: building it touches the configured checkpointer

    try:  # a failure here (e.g. Ollama down while re-embedding) is logged; /ready then reports it
        ready = ensure_ready()  # data/ from ai/seed/ if deleted; index rebuilt if missing or outdated
        # one line in logs/agent.log: how many seed files came back
        log.info("data ready: %d file(s) restored, index %s", len(ready["seeded"]),
                 "up to date" if ready["ingest"] == "skipped" else "rebuilt")  # visible in logs/agent.log
    except Exception:  # keep serving; readiness tells the backend we are not ready
        log.exception("could not prepare ai/data at start-up")  # full trace in logs/agent.log
    try:  # a broken checkpointer must not stop the service; the first question will report the error
        get_graph()  # compile once, in this thread, before parallel questions (and open SQLite if configured)
        log.info("K1 graph ready (checkpointer: %s)", get_settings().checkpointer)  # visible in logs/agent.log
    except Exception:  # e.g. MongoDB down with CHECKPOINTER=mongo
        log.exception("could not prepare the K1 graph at start-up")  # full trace in logs/agent.log
    datawatch.start(get_settings().folder_check_seconds)  # ai/data/ deleted while running -> back within seconds
    yield  # the service runs here
    datawatch.stop()  # end the background check


def create_app() -> FastAPI:  # used here by  and at module level
    """Application factory: build and configure the agent service."""
    s = get_settings()  # current configuration
    setup_logging(s.log_level)  # same format as uvicorn's lines
    setup_tracing()  # OpenTelemetry export if OTEL_ENDPOINT is set
    app = FastAPI(title="K1 agent service", version="0.1.0", lifespan=lifespan,  # the application object
                  # shown in the OpenAPI page at http://127.0.0.1:8110/docs
                  description="Permission-aware knowledge assistant (LangGraph); called by the K1 backend only")

    @app.middleware("http")  # runs for every HTTP request, before and after its route
    async def request_context(request: Request, call_next):  # -> the route's response, with the x-request-id header added
        """Request id, timing, error safety net and access log for every request."""
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]  # the backend's id, or a new one
        t0 = time.perf_counter()  # start timer
        if request.url.path != "/health" and datawatch.needs_repair():  # ai/data/ (partly) deleted
            await run_in_threadpool(datawatch.check)  # put it back before the route reads it (may re-index)
        try:  # the route may raise
            resp = await call_next(request)  # run the route
        except Exception:  # never leak stack traces to callers
            log.exception("unhandled error rid=%s", rid)  # full trace goes to logs/agent.log only
            # generic error body with the request id
            # a generic 500 body: the stack trace stays in logs/agent.log
            resp = JSONResponse({"error": "internal_error", "request_id": rid}, status_code=500)
        resp.headers["x-request-id"] = rid  # echo the id back
        incr(f"http.{resp.status_code}")  # count responses per status code
        if request.url.path not in ("/health",):  # skip the probe the start script polls
            # one access-log line per request
            # access line in logs/agent.log: request id, method, path, status
            log.info("rid=%s %s %s %s %.1fms", rid, request.method, request.url.path, resp.status_code,
                     (time.perf_counter() - t0) * 1000)  # duration in milliseconds
        return resp  # response with the x-request-id header

    from .routes import router  # imported here so importing agent_api.main stays cheap

    app.include_router(router)  # mount the /v1 routes

    @app.get("/health", tags=["ops"])  # liveness probe: start-all.* poll it until the service is up
    def health() -> dict:  # -> {"status": "ok", ...} as long as the process answers
        """Liveness probe: the process is running."""
        return {"status": "ok", "service": "agent"}  # process is up

    @app.get("/ready", tags=["ops"])  # readiness probe: the backend's /ready forwards it (503 until the index is usable)
    def ready() -> JSONResponse:  # -> 200 when the index is complete and built with the configured embeddings, else 503
        """Readiness probe: the index exists and matches the configured embeddings (and the graph, if on)."""
        from core.bootstrap import _graph_file  # data/graph/kb.json

        checks: dict = {}  # results of each check
        try:  # the store may be unreachable
            kb = get_store("kb")  # JSON file or MongoDB collection
            checks["kb_chunks"] = kb.count()  # number of chunks
            checks["kb_fingerprint_ok"] = kb.stored_fingerprint in (None, kb.fingerprint)  # same embedding space?
            if s.graphrag:  # the graph is part of the index
                checks["graph_ok"] = _graph_file().exists()  # built?
        except Exception as exc:  # backend unreachable or misconfigured
            checks["kb"] = f"error: {exc}"  # report the error
        # ready only with chunks, matching embeddings and (if on) the graph
        # ready = chunks indexed, same embeddings as configured, knowledge graph present (when GRAPHRAG is on)
        ok = checks.get("kb_chunks", 0) > 0 and checks.get("kb_fingerprint_ok") is True and checks.get("graph_ok", True)
        if not ok and "kb" not in checks:  # tell the operator how to fix it
            checks["hint"] = "run: python -m scripts.ingest_knowledge --force   (inside ai/)"  # rebuild the index
        # 503 tells the backend (and an orchestrator) not to send traffic
        # the probe's answer: what was checked and with which configuration
        return JSONResponse({"ready": ok, "checks": checks, "config": s.describe()}, status_code=200 if ok else 503)

    # counters for monitoring; needs the X-Service-Token like the /v1 routes
    @app.get("/metrics", tags=["ops"], dependencies=[Depends(require_service_token)])
    def metrics() -> dict:  # -> request counts per status, cache hits, latencies (core/telemetry.py)
        """Latency percentiles per graph node and counters (k1.post_filter_denials must stay 0)."""
        return {"latency": latency_summary(), "counters": dict(COUNTERS)}  # latency per node + counters

    log.info("agent service configured: %s", s.describe())  # active backends at start-up (never secrets)
    return app  # configured app


# used here by create_app, health, metrics, ready; tested in test_agent_api.py
app = create_app()  # module-level app object ("agent_api.main:app")
