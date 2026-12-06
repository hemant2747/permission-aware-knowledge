# ai/ - the K1 agent service

Everything AI lives here: the K1 LangGraph (router, per-department retrievers, ACL re-check, injection scan,
GraphRAG, cited synthesis, citation validation, PII redaction, hash-chained audit), the LLM and embedding
factories, the vector store (JSON files or MongoDB), the knowledge graph, the permission-scoped semantic cache and
the corpus. It runs as its own FastAPI service on **127.0.0.1:8110** and is called **only by the backend** (shared
secret `AGENT_SERVICE_TOKEN` in the `X-Service-Token` header). The backend sends the caller's identity (tenant,
groups, clearance) with every request; browsers never reach this service.

Paths in this folder's code comments (`core/...`, `k1/...`) are relative to `ai/`.

## Run

`./start-all.sh` at the repository root does all of this. By hand (inside `ai/`):

```bash
python -m venv .venv && .venv/bin/pip install -e ".[all]"   # Windows: .venv\Scripts\pip
.venv/bin/python -m scripts.ingest_knowledge --if-needed      # data/ from seed/ + index (vectors + graph)
.venv/bin/python -m agent_api                                  # serve on AGENT_HOST:AGENT_PORT (add --reload while coding)
```

Settings come from the repository's `.env` (an optional `ai/.env` overrides it). Logs go to stderr; `start-all.*`
append them to `../logs/agent.log`.

## API (all `/v1` routes need `X-Service-Token`)

| Route | What |
|---|---|
| `POST /v1/ask` | `{"query", "user": {id, tenant, groups, clearance}}` -> `{query_id, answer, citations, refused, cached, audit_hash, timings}` |
| `POST /v1/ask/stream` | the same as Server-Sent Events: `step` per graph node (with a label), then `answer` |
| `POST /v1/documents` | `{"user"}` -> documents this user may read (same filter as the search) |
| `POST /v1/documents/{doc_id}` | that document's chunks; **404 both when missing and when not allowed** (no existence leak) |
| `POST /v1/admin/ingest` | re-index `data/corpus` (incremental; `{"force": true}` rebuilds) |
| `GET /v1/admin/audit/verify`, `GET /v1/admin/audit/recent?n=` | hash chain check; newest entries (ids + hashes + denials) |
| `GET /v1/admin/stats`, `POST /v1/admin/cache/clear` | index / graph / cache / safety counters; empty the cache |
| `POST /v1/admin/eval`, `GET /v1/admin/eval` | run the evaluation suites in the background; status + report |
| `GET /health`, `GET /ready`, `GET /metrics` | liveness, readiness (index + graph built with the current embeddings), latency (token needed) |

The ask responses are an **allow-list**: denied documents, quarantined chunks and the chunks the model saw are
never part of them (they go to the audit log and the admin routes). Interactive docs: http://127.0.0.1:8110/docs.

## Layout

```text
agent_api/   HTTP layer: main.py (app, middleware, probes), routes.py (/v1), security.py (service token),
             datawatch.py (keeps data/ complete while running), __main__.py (start command)
core/        config.py (settings), bootstrap.py (data/ from seed/ + index; missing()/heal()), llm.py, embeddings.py,
             vectorstore/ (json_store, mongo_store), chunking.py (6 strategies), ingest.py (incremental),
             retrieval.py (dense + BM25 -> RRF -> rerank -> MMR), graphrag.py, cache.py, guardrails.py, audit.py,
             checkpoint.py, telemetry.py, text.py, logs.py
k1/          acl.py (the policy, twice), agents.py (graph nodes), graph.py (wiring, ask_k1, stream_k1),
             evaluate.py (QA, ACL leak, injection ablation, refusal, PII, latency + safety gates)
scripts/     ingest_knowledge (--force / --if-needed), doctor, demo, chunking_experiment, make_corpus
seed/        committed corpus (corpus/*.md), users.json, revoked_docs.json + the data README, copied into data/
data/        generated (safe to delete, also while running): corpus copy, vectors*/, graph/, audit/, eval/.
             Checked before every request and every FOLDER_CHECK_SECONDS (default 5) and recreated - agent_api/datawatch.py
tests/       offline tests (conftest pins a fake LLM, hash embeddings, JSON vectors, a temp data dir)
```

## Tools

```bash
.venv/bin/python -m pytest -q                         # offline test suite
.venv/bin/python -m scripts.doctor                    # OK / FAIL: LLM, embeddings, store, graph, ACL filter, one question
.venv/bin/python -m scripts.demo                      # three users, a poisoned page, PII, audit - in the terminal
.venv/bin/python -m k1.evaluate                       # report -> data/eval/k1_report.json; exit 1 if a safety gate fails
.venv/bin/python -m scripts.chunking_experiment --k 1 # compare the six chunking strategies (retrieval only)
.venv/bin/python -m scripts.make_corpus               # regenerate ai/seed/corpus + users (after editing the script)
```
