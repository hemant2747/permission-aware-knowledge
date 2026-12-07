"""app - the K1 backend (public API gateway).

Modules
    main.py          FastAPI app: middleware, CORS, /health, /ready, /metrics, /auth/*   (python -m app starts it)
    routes.py        /k1 routes: identity from the token, role checks, rate limits, then forward to the agent
    agent_client.py  HTTP client for the agent service (service token, request id, error mapping)
    auth.py          dev JWT / Entra ID token validation -> Principal; require_admin
    config.py        settings from the shared .env (BACKEND_*, AGENT_*, AUTH_*)
    bootstrap.py     recreates backend/data/ (test users, README) from backend/seed/ when it is missing
    logs.py          log format shared with uvicorn ([backend] tag)
    __main__.py      start command

Used by
    python -m app (backend/app/__main__.py), started by start-all.* and backend/Dockerfile; backend/tests.

Outcome
    nothing runs on import; the package groups the backend.
"""
