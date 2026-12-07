"""core/ - the platform layer under the K1 agents.

Purpose
    Holds everything that is not specific to K1's permission model: configuration (config.py), the chat-model
    factory (llm.py), embeddings (embeddings.py), vector stores (vectorstore/), chunking strategies
    (chunking.py), ingestion (ingest.py), hybrid retrieval (retrieval.py), GraphRAG (graphrag.py), the
    permission-scoped semantic cache (cache.py), guardrails for injection and PII (guardrails.py), the audit log
    (audit.py), LangGraph checkpointers (checkpoint.py), telemetry (telemetry.py), text helpers (text.py),
    log format (logs.py) and the data/ bootstrap (bootstrap.py: recreates ai/data/ from ai/seed/ and keeps the
    index current).

Outcome
    reset_all() clears every cached singleton so new environment variables take effect without
    restarting Python.

Used by
    tests/conftest.py, tests/test_platform.py, tests/test_k1.py (they switch backends at runtime).
"""
from __future__ import annotations  # postponed annotations (Python 3.10 compatible typing)


# used by scripts/chunking_experiment.py (_sweep); tested in conftest.py, test_agent_api.py, test_platform.py
def reset_all() -> None:  # forget every cached object (settings, models, stores, graph) - tests and env switches call it
    """Forget every cached singleton. Call after changing environment variables (tests, notebooks)."""
    # imported inside the function so importing "core" stays cheap and free of circular imports
    # imported here (not at the top) so that importing core stays cheap
    from . import checkpoint, config, embeddings, graphrag, llm, retrieval, vectorstore

    config.get_settings.cache_clear()  # next get_settings() re-reads env vars and .env
    embeddings.get_embeddings.cache_clear()  # next get_embeddings() builds the provider from the new settings
    llm.reset_models()  # drop cached chat models (provider or model may have changed)
    vectorstore.reset_stores()  # drop cached store objects and the MongoDB client (backend may have changed)
    checkpoint.reset_checkpointer()  # next graph build gets a checkpointer for the new CHECKPOINTER value
    retrieval.reset_bm25()  # BM25 indexes belong to the old stores
    graphrag.KnowledgeGraph._CACHE.clear()  # loaded graphs may come from another DATA_DIR
