# backend/ - the K1 public API

The only service users reach (through the Next.js frontend's `/api` proxy). It authenticates every request, turns
the token into a **permission scope** (tenant, groups, clearance), checks roles and rate limits, and forwards the
work to the agent service in `ai/` together with that scope. It holds no documents and no AI libraries: FastAPI,
httpx and PyJWT only. Listens on **127.0.0.1:8010**.

Paths in this folder's code comments (`app/...`, `data/...`) are relative to `backend/`.

## What it enforces

- **Who you are**: `AUTH_MODE=dev` mints HS256 tokens for the 8 sample users in `data/users.json` (recreated from
  `seed/users.json` when missing; only with `ENV=local`); `AUTH_MODE=entra` validates Microsoft Entra ID access
  tokens (signature, issuer, audience, expiry) against the tenant's published keys. Clearance comes from the dev
  token, or from Entra app roles `Clearance.0` .. `Clearance.3` (highest wins, else `ENTRA_DEFAULT_CLEARANCE`).
- **What you may see**: the identity sent to the agent is `Principal.identity()` from the validated token. The
  request bodies have no identity fields; anything extra in a body is dropped, so nobody can ask "as" someone else.
- **What you may do**: re-indexing, the audit log, statistics, the cache and the evaluation need the `Admin` role
  (`frank` in dev mode); asking and reading your documents need any valid token.
- **How often**: at most `RATE_LIMIT_PER_MINUTE` questions per user per minute (429 + `Retry-After`).
- **What the agent sees**: the shared `X-Service-Token`, the request id, the scope and validated input; never the
  user's token.
- **Clear failures**: agent stopped → 503, agent too slow → 504, agent crashed → 502 (with the request id), service
  tokens differ → 502 with a configuration hint; 404/409/422 from the agent pass through. A streamed answer whose
  agent connection breaks mid-way ends with an `event: error` the browser understands.

## Routes

| Route | Who | What |
|---|---|---|
| `POST /k1/ask` | any (rate-limited) | `{"query"}` -> `{query_id, answer, citations, refused, cached, audit_hash, timings}` |
| `POST /k1/ask/stream` | any (rate-limited) | the same as Server-Sent Events (`step` per graph node, then `answer`) |
| `GET /k1/documents`, `GET /k1/documents/{id}` | any | your documents; a hidden document is 404 like a missing one |
| `POST /k1/admin/ingest`, `GET /k1/admin/stats`, `POST /k1/admin/cache/clear` | Admin | index management |
| `GET /k1/admin/audit/verify`, `GET /k1/admin/audit/recent?n=` | Admin | hash chain check, newest entries |
| `POST /k1/admin/eval`, `GET /k1/admin/eval` | Admin | evaluation suites in the background; status + report |
| `GET /auth/dev-users`, `POST /auth/dev-token?user=`, `GET /auth/me` | - / - / any | sign-in (dev only) and current scope |
| `GET /health`, `GET /ready`, `GET /metrics` | - / - / any | liveness, readiness of both services, counters |

## Run

`./start-all.sh` at the repository root does this. By hand (inside `backend/`):

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"   # Windows: .venv\Scripts\pip
.venv/bin/python -m app                                      # serve on BACKEND_HOST:BACKEND_PORT (add --reload while coding)
.venv/bin/python -m pytest -q                                # tests against an in-process fake agent
```

Settings come from the repository's `.env` (an optional `backend/.env` overrides it): `BACKEND_HOST`,
`BACKEND_PORT`, `AGENT_URL`, `AGENT_SERVICE_TOKEN`, `AGENT_TIMEOUT_S`, `AUTH_MODE`, `JWT_SECRET`,
`ENTRA_TENANT_ID`, `ENTRA_AUDIENCE`, `ENTRA_DEFAULT_CLEARANCE`, `RATE_LIMIT_PER_MINUTE`, `CORS_ORIGINS`. Logs go to
stderr; `start-all.*` append them to `../logs/backend.log`, one line per request with the user.

## Layout

```text
app/main.py           FastAPI app: request ids, access log, CORS, /health, /ready, /metrics, /auth/*
app/routes.py         /k1 routes: scope from the token, role checks, rate limits, then forward to the agent
app/agent_client.py   httpx client for the agent: service token, request id, error mapping, SSE relay
app/auth.py           dev JWT / Entra ID validation -> Principal (tenant, groups, clearance, roles); require_admin;
                      rate_limit
app/config.py         settings
app/logs.py           log format ([backend] tag, shared with uvicorn)
app/__main__.py       start command (python -m app)
app/bootstrap.py      recreates data/ from seed/ when it is missing (start-up and before reading users)
app/datawatch.py      keeps data/ complete while running: checked before every request and every FOLDER_CHECK_SECONDS
seed/users.json       the 8 sample users (written by ai/scripts/make_corpus.py), copied to data/users.json
tests/                conftest.py (fake agent over httpx.ASGITransport) and test_api.py
```
