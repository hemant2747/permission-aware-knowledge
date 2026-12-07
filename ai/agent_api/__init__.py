"""agent_api - the HTTP layer of the AI agent service (ai/).

Modules
    main.py       FastAPI app: middleware, /health, /ready, /metrics      (python -m agent_api starts it)
    routes.py     /v1 routes: ask (+ streaming), documents, admin (ingest, audit, stats, cache, evaluation)
    security.py   X-Service-Token check (only the backend may call this service)
    datawatch.py  recreates ai/data/ while running (checked before every request and every FOLDER_CHECK_SECONDS)
    __main__.py   start command (uvicorn with host/port/log format from the settings)

Used by
    python -m agent_api (agent_api/__main__.py), started by start-all.* and ai/Dockerfile; tests/test_agent_api.py.

Outcome
    nothing runs on import; the package groups the HTTP layer.
"""
