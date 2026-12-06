"""scripts/ingest_knowledge.py - command line for building the K1 index ("kb" collection + knowledge graph).

Purpose
    Load every document in DATA_DIR/corpus/*.md (front matter = identity + ACL: tenant, allowed_groups,
    sensitivity), split it with CHUNK_STRATEGY, embed the chunks with EMBEDDING_PROVIDER, write them to
    VECTOR_BACKEND, and - with GRAPHRAG=true - extract entities and relations into the knowledge graph.
    Before anything else it recreates ai/data/ from ai/seed/ if the folder (or a file in it) was deleted.
    The work itself is in core/bootstrap.py and core/ingest.py; this file is the command line around it.

        python -m scripts.ingest_knowledge              # seed data/, then index changed documents (incremental)
        python -m scripts.ingest_knowledge --force      # seed data/, then drop and rebuild (after changing EMBEDDING_*)
        python -m scripts.ingest_knowledge --if-needed  # seed data/, rebuild only if empty, built by another model or
                                                        # chunking setup, the corpus changed, or the graph is missing
                                                        # (start-all runs this)

Outcome
    VECTOR_BACKEND=json  -> VECTOR_DIR/kb.json (data/vectors/ offline, data/vectors-<model>/ with a local profile)
    VECTOR_BACKEND=mongo -> the "kb" collection in MONGO_DB plus its vector search index (waits until queryable)
    GRAPHRAG=true        -> DATA_DIR/graph/kb.json (+ kg_kb_nodes / kg_kb_edges in MongoDB with the mongo backend)
    Prints what was restored from the seed and {"collection", "docs", "skipped", "chunks", "removed", "graph", ...}.

Used by
    start-all.sh / start-all.ps1 (--if-needed before the agent starts), ai/Dockerfile, tasks.ps1 / Makefile "ingest".

Uses
    core/bootstrap.py (ensure_data, ensure_ready, ingest).
"""
from __future__ import annotations  # postponed annotations

import argparse  # --force / --if-needed flags

from core.bootstrap import KNOWLEDGE as KB  # collection name "kb"
from core.bootstrap import ensure_data, ensure_ready, ingest  # the implementation
from core.embeddings import fingerprint  # embedding fingerprint for the "skipped" message

if __name__ == "__main__":  # python -m scripts.ingest_knowledge [--force | --if-needed]
    ap = argparse.ArgumentParser(description="Build the K1 index (vectors + knowledge graph)")  # parser
    ap.add_argument("--force", action="store_true", help="drop the collection and rebuild it")  # rebuild flag
    # start-script mode
    ap.add_argument("--if-needed", action="store_true", help="rebuild only if empty, outdated or changed")
    a = ap.parse_args()  # parse options
    if a.if_needed:  # start-script mode
        out = ensure_ready()  # seed data/ + rebuild if needed
        for note in out["seeded"]:  # files restored or updated from ai/seed/
            print({"data": note})  # one line each in logs/agent.log
        if out["ingest"] == "skipped":  # already matches the configured embeddings, chunking and files
            print({"collection": KB, "ingest": "skipped", "reason": f"up to date ({fingerprint()})"})  # nothing to do
        else:  # rebuilt
            print({"ingest": "rebuilt", "reason": out["reason"]})  # why
            print(out["ingest"])  # build summary
    else:  # explicit run
        for note in ensure_data():  # data/ folders and seed files first
            print({"data": note})  # what was restored
        print(ingest(a.force))  # run and print the summary
