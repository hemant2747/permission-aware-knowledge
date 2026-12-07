"""scripts/ - command-line tools, run as modules from the ai/ folder:

    python -m scripts.ingest_knowledge [--force]   build the K1 index (vectors + knowledge graph)
    python -m scripts.doctor                       check the configured LLM, embeddings, store, ACL filter, graph
    python -m scripts.demo                         the K1 story in the terminal (three users, injection, PII, audit)
    python -m scripts.chunking_experiment [--k 3]  compare chunking strategies (retrieval only)
    python -m scripts.make_corpus                  regenerate the sample corpus and users in ai/seed/

Used by
    start-all.* (python -m scripts.ingest_knowledge --if-needed before the agent starts), Makefile and tasks.ps1
    (ingest, doctor, demo, chunking, corpus), you.

Outcome
    nothing runs on import; each script prints its result and exits with 0 (ok) or 1.
"""
