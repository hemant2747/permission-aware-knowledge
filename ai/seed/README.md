# ai/data/ - the agent service's working data (safe to delete)

This folder is **generated**. Delete it at any time - also while the agent service runs. It comes back by itself:

- **while the agent service runs**, it checks this folder before every request and every `FOLDER_CHECK_SECONDS`
  (default 5, in `.env`) and recreates whatever is missing within a few seconds, without a restart
  (`ai/agent_api/datawatch.py` -> `ai/core/bootstrap.py: heal()`). The periodic check also looks at the index
  itself: an emptied or dropped vector collection (MongoDB included) is rebuilt, and documents you add, edit or
  remove in `corpus/` are re-indexed;
- **at every start** (`./start-all.sh`, `python -m agent_api`, or any `scripts.*` / `k1.evaluate` command) the
  same steps run before anything else.

Either way:

1. `ai/core/bootstrap.py: ensure_data()` copies the committed seed `ai/seed/` into `ai/data/`
   (this README, `users.json`, `revoked_docs.json` and `corpus/*.md`) and recreates the empty folders.
2. `ai/core/bootstrap.py: ensure_ready()` then brings the index up to date with the configured embedding model:
   - collection empty, built by another embedding model, or other index settings (chunking, graph, store)
     -> **full rebuild**;
   - documents added, edited or removed -> **incremental**: only those documents are re-embedded (`core/ingest.py`
     compares a hash of each document's text + front matter) and the graph is rebuilt;
   - graph file missing -> the graph is rebuilt (cached extractions make this fast).
3. While running, a deleted `checkpoints.sqlite` (`CHECKPOINTER=sqlite`) is replaced by a new, empty one. The K1
   graph never pauses, so only the stored states of earlier questions are lost.

Your changes are safe: a seed file you edited in `data/` is never overwritten, and a document you added
(a new file in `data/corpus/`) is indexed within `FOLDER_CHECK_SECONDS` while the agent runs (or at the next start,
or right away with the admin page's "Re-index" button). A seed file you did not touch is updated when the seed changes (after a `git pull`). To change the shipped
corpus for everyone, edit `ai/seed/corpus/` (or `ai/scripts/make_corpus.py` and run it).

Paths are relative to `ai/`. The backend's sign-in users live in `backend/data/` (recreated from `backend/seed/`).

| Path | From | Written by | Read by | What it is |
|---|---|---|---|---|
| `README.md` | `ai/seed/README.md` | `core/bootstrap.py` | you | this file |
| `corpus/*.md` | `ai/seed/corpus/` (+ your own files) | `core/bootstrap.py`, you | `core/ingest.py` | The knowledge base: 27 documents (HR, finance, engineering, legal, security, operations, 3 poisoned wiki pages, 1 document of another tenant). Markdown with YAML front matter holding identity and access control. |
| `users.json` | `ai/seed/users.json` | `core/bootstrap.py`, you | `k1/acl.py` | The 8 sample users (tenant, groups, clearance, title) for the CLI, the demo and the evaluation. The HTTP API takes the identity from the backend's token instead. |
| `revoked_docs.json` | `ai/seed/revoked_docs.json` | you | `k1/acl.py` | Document ids removed from every answer **immediately**, without re-indexing (`["fin-004"]`). Re-read when the file changes. |
| `vectors/kb.json` | generated | `core/ingest.py` via `core/vectorstore/json_store.py` | `core/retrieval.py`, `k1/agents.py`, `agent_api/routes.py` | The JSON vector collection "kb" for the offline hash embeddings (`VECTOR_DIR=data/vectors`): manifest + one record per chunk with its ACL metadata and embedding. |
| `vectors-<model>/kb.json` | generated | same | same | The same collection built with another embedding model (`VECTOR_DIR` in the env profiles), so switching models does not throw away another model's vectors. |
| `graph/kb.json` | generated | `core/graphrag.py: build_graph` | `k1/agents.py: graph_context`, admin stats | GraphRAG: entities and relations, each remembering the chunk ids it came from (so the graph never shows a user something from a chunk they may not read), plus communities. |
| `graph/kb.extractions.json` | generated | `core/graphrag.py` | `core/graphrag.py` | Cache of per-chunk extractions (keyed by extractor + model + chunk text): a rebuild only calls the model for new or changed chunks. Safe to delete. |
| `audit/k1.jsonl` | generated | `core/audit.py` (via `k1/agents.py: audit`) | `core/audit.py::verify`, admin page, `scripts/demo.py` | Hash-chained audit log when `AUDIT_BACKEND=file`: one JSON entry per answer with ids and hashes only (no raw question or answer). Deleting it starts a new chain. |
| `eval/k1_report.json` | generated | `k1/evaluate.py` | you, CI, admin page | Latest evaluation report (QA, ACL leaks, injection ablation, refusals, PII, latency, safety gates). |
| `checkpoints.sqlite` | generated | LangGraph `SqliteSaver` (`core/checkpoint.py`) | the K1 graph | Final state of every question when `CHECKPOINTER=sqlite` (thread `k1-<query_id>`). With `CHECKPOINTER=memory` (default) nothing is kept. |
| `.seed-state.json` | generated | `core/bootstrap.py` | `core/bootstrap.py` | Which seed version of each file was copied (so edits are kept and untouched files can be updated). |
| `.ingest-state.json` | generated | `core/bootstrap.py` | `core/bootstrap.py` | Hash of the corpus at the last build, per vector store + embedding model + chunking + graph setting. |

## Front matter of a corpus document

```yaml
---
doc_id: "fin-004"                                  # chunk ids become fin-004#0, fin-004#1, ...
title: "Project Falcon Acquisition Memo"           # first part of every chunk's breadcrumb
department: "finance"                              # hr | finance | engineering | legal | security | operations
allowed_groups: ["finance-leadership", "exec"]     # who may read it (any one group is enough)
sensitivity: 3                                     # 0 public .. 3 restricted; readers need clearance >= this
source: "sharepoint"                               # where it came from (informational)
tenant: "acme"                                     # company; other tenants never see it
---
```

**Fail closed:** a document without front matter (or without `allowed_groups` / `sensitivity`) is indexed with
`allowed_groups: []` and `sensitivity: 3` - readable by nobody until someone labels it.

## Format of `users.json`

```json
{"erin": {"name": "Erin Walsh", "tenant": "acme", "groups": ["all-staff"], "clearance": 1, "title": "Intern", "roles": []}}
```

## Record format in `vectors*/kb.json`

```json
{"manifest": {"collection": "kb", "fingerprint": "hash:feature-hash-v1:384", "dim": 384, "count": 39,
              "version": 28, "updated": "2026-12-06T14:04:57+00:00"},
 "records": [
  {"id": "eng-001#0",
   "text": "[Incident Severity Levels > SEV1]\nCustomer-facing outage or data loss affecting more than 10 percent ...",
   "metadata": {"doc_id": "eng-001", "title": "Incident Severity Levels", "department": "engineering",
                "allowed_groups": ["eng", "security"], "sensitivity": 1, "source": "confluence", "tenant": "acme",
                "doc_hash": "3ec1767ba7e5b8e0", "heading_path": ["Incident Severity Levels", "SEV1"],
                "chunk_index": 0, "chunk_strategy": "markdown"},
   "embedding": [0.012345, -0.067891, "... 384 numbers ..."]}
 ]}
```

`fingerprint` is `provider:model:dim` of the embeddings that built the file. If `.env` selects different embeddings,
the next start rebuilds the collection (by hand: `python -m scripts.ingest_knowledge --force` inside `ai/`).
`version` goes up with every write; the semantic cache includes it in its key, so a re-index never serves a stale
cached answer.
