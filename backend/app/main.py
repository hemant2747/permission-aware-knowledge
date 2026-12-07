"""app/main.py - the backend: the public API that the Next.js frontend calls.

Purpose
    The backend is the only service that faces users. It
      * authenticates every request (dev JWT or Entra ID - app/auth.py) and checks roles;
      * forwards the work to the AI agent service (app/agent_client.py) - it never runs the agents itself;
      * gives every request an id, passes it to the agent, and logs one access line per request with the user;
      * never leaks stack traces (generic 500 body with the request id);
      * answers health/readiness probes, including whether the agent service is up and ready;
      * keeps backend/data/ complete: checked before every request and every FOLDER_CHECK_SECONDS, and copied
        back from backend/seed/ if it was deleted (app/datawatch.py).

        frontend (Next.js :3010) -> backend (this, :8010) -> agent service (ai/, :8110)

Outcome
    `python -m app` (app/__main__.py) serves on BACKEND_HOST:BACKEND_PORT (127.0.0.1:8010):
        /docs              interactive API documentation
        /k1/...            the knowledge assistant routes (app/routes.py)
        /health            liveness of the backend process
        /ready             backend config + the agent's /ready (503 until the agent is ready)
        /metrics           backend counters + the agent's latency/counters (authenticated)
        /auth/dev-users    dev users for the sign-in page (ENV=local, AUTH_MODE=dev only)
        /auth/dev-token    dev token for one of them (ENV=local, AUTH_MODE=dev only)
        /auth/me           the caller as the backend sees it (id, tenant, groups, clearance, roles, is_admin)

Used by
    app/__main__.py (uvicorn), tests/test_api.py, backend/Dockerfile.

Uses
    app/config.py, app/logs.py, app/auth.py, app/agent_client.py, app/routes.py, app/datawatch.py, FastAPI.
"""
from __future__ import annotations  # postponed annotations

import logging  # access and error logs
import time  # request duration
import uuid  # request ids
from collections import Counter  # per-status counters
from contextlib import asynccontextmanager  # startup/shutdown

from fastapi import Depends, FastAPI, Request  # app, dependencies, request object
from fastapi.middleware.cors import CORSMiddleware  # browser origins
from fastapi.responses import JSONResponse  # explicit status codes
from starlette.concurrency import run_in_threadpool  # file copies off the event loop

from . import agent_client, datawatch  # calls to the agent service; backend/data/ kept complete
from .auth import Principal, dev_users, get_principal, mint_dev_token  # authentication
from .bootstrap import ensure_data  # backend/data/ from backend/seed/
from .config import get_settings  # settings
from .logs import setup_logging  # log format

# used here by lifespan, request_context
log = logging.getLogger("api")  # logger "api"
# used here by metrics, request_context
COUNTERS: Counter = Counter()  # http.<status> counts for /metrics


# used here by create_app
@asynccontextmanager
# runs once: before the first request (backend/data) and after the last (stop the background check)
async def lifespan(app: FastAPI):
    """Start-up and shutdown hooks (including the background check of backend/data/)."""
    s = get_settings()  # settings
    log.info("backend configured: %s", s.describe())  # where requests go (never secrets)
    if not s.agent_service_token:  # works only if the agent also has no token (ENV=local)
        # visible in logs/backend.log
        log.warning("AGENT_SERVICE_TOKEN is empty - set the same value for backend and agent in .env")
    datawatch.start(s.folder_check_seconds)  # backend/data/ deleted while running -> back within seconds
    yield  # the app runs here
    datawatch.stop()  # end the background check
    await agent_client.close()  # release pooled connections


def create_app() -> FastAPI:  # used here by  and at module level
    """Application factory: build and configure the backend."""
    s = get_settings()  # current configuration
    setup_logging(s.log_level)  # same format as uvicorn's lines
    ensure_data()  # recreate backend/data/ (test users, README) if it was deleted
    # the application object
    app = FastAPI(title="K1 backend - Permission-Aware Knowledge Assistant", version="0.1.0", lifespan=lifespan,
                  # shown in the OpenAPI page at http://127.0.0.1:8010/docs
                  description="Public API: authentication, permission scope, rate limits, and the gateway to the K1 agent")
    # browsers may call the API directly from these origins (the Next.js frontend normally proxies via /api)
    app.add_middleware(CORSMiddleware, allow_origins=s.cors_list, allow_credentials=False,
                       # the browser may send these headers on GET and POST
                       allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type", "x-request-id"])

    @app.middleware("http")  # runs for every HTTP request, before and after its route
    async def request_context(request: Request, call_next):  # -> the route's response, with the x-request-id header added
        """Request id, timing, error safety net and access log for every request."""
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]  # the frontend's id, or a new one
        request.state.rid, request.state.user = rid, "-"  # routes read the id; set the user when authenticated
        t0 = time.perf_counter()  # start timer
        if request.url.path != "/health" and datawatch.needs_repair():  # backend/data/ (partly) deleted
            await run_in_threadpool(datawatch.check)  # copy it back before the route reads it
        try:  # the route may raise
            resp = await call_next(request)  # run the route
        except Exception:  # never leak stack traces
            log.exception("unhandled error rid=%s", rid)  # full trace in logs/backend.log only
            resp = JSONResponse({"error": "internal_error", "request_id": rid}, status_code=500)  # generic body
        resp.headers["x-request-id"] = rid  # lets a client quote the id
        COUNTERS[f"http.{resp.status_code}"] += 1  # count per status
        if request.url.path != "/health":  # skip the probe the start script polls
            # one access-log line per request, with the authenticated user
            log.info("rid=%s user=%s %s %s %s %.1fms", rid, request.state.user, request.method, request.url.path,
                     resp.status_code, (time.perf_counter() - t0) * 1000)  # duration in milliseconds
        return resp  # response with the x-request-id header

    from .routes import router  # the /k1 routes

    app.include_router(router)  # mount them

    @app.get("/health", tags=["ops"])  # liveness probe: start-all.* poll it until the backend is up
    def health() -> dict:  # -> {"status": "ok"} as long as the process answers
        """Liveness probe: the backend process is running."""
        return {"status": "ok", "service": "backend"}  # process is up

    @app.get("/ready", tags=["ops"])  # readiness probe: the frontend's System page and e2e/smoke.py call it (through /api/ready)
    async def ready() -> JSONResponse:  # -> 200 when the backend is configured and the agent answers its own /ready, else 503
        """Readiness: the agent service answers /ready with 200 (index built, embeddings match, graph present)."""
        code, agent = await agent_client.probe("/ready")  # the agent's own readiness
        ok = code == 200  # ready only if the agent is
        body = {"ready": ok, "backend": s.describe(), "agent": agent, "agent_status": code}  # both views
        return JSONResponse(body, status_code=200 if ok else 503)  # 503 until the agent is ready

    @app.get("/metrics", tags=["ops"])  # counters for monitoring (admins only)
    # -> request counts of the backend and the agent's metrics
    async def metrics(request: Request, p: Principal = Depends(get_principal)) -> dict:
        """Backend counters and the agent's latency percentiles (requires a valid token)."""
        agent = await agent_client.call("GET", "/metrics", request.state.rid)  # agent latency + counters
        return {"backend": {"counters": dict(COUNTERS)}, "agent": agent}  # both services

    @app.get("/auth/dev-users", tags=["auth"])  # the sign-in page's user list (ENV=local + AUTH_MODE=dev only)
    def list_dev_users() -> dict:  # -> {"users": [...]} from backend/data/users.json
        """Dev users for the sign-in page (ENV=local and AUTH_MODE=dev only)."""
        return {"users": dev_users()}  # id, title, roles - no secrets

    @app.post("/auth/dev-token", tags=["auth"])  # dev sign-in: a signed token for a test user (ENV=local + AUTH_MODE=dev only)
    def dev_token(user: str) -> dict:  # -> {"access_token": ..., "token_type": "bearer"}
        """Dev token for a user in data/users.json (ENV=local and AUTH_MODE=dev only)."""
        return {"access_token": mint_dev_token(user), "token_type": "bearer"}  # token for the Authorization header

    @app.get("/auth/me", tags=["auth"])  # who the token belongs to (the frontend shows it in the top bar)
    def me(p: Principal = Depends(get_principal)) -> dict:  # -> id, tenant, groups, clearance, name, title, is_admin
        """The caller as the backend sees it (the frontend shows name, scope and hides the admin page for others)."""
        return {**p.model_dump(), "is_admin": p.is_admin}  # id, tenant, groups, roles, is_admin

    return app  # configured app


# used here by create_app, dev_token, health, list_dev_users; tested in backend/test_api.py
app = create_app()  # module-level app object ("app.main:app")
