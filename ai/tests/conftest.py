"""tests/conftest.py - shared pytest setup for the agent service: every test runs offline against a copy of data/.

Purpose
    LLM_PROVIDER=fake + EMBEDDING_PROVIDER=hash + VECTOR_BACKEND=json means the suite needs no network,
    no GPU and no database. The MongoDB code path (filters, audit, cache of versions) is exercised with mongomock
    (tests/test_platform.py).

    The environment is pinned at IMPORT time - before any test module imports the app - so the repo's
    shared .env (for example LLM_PROVIDER=ollama) never leaks into the tests, and nothing is written under data/.

Outcome
    A temporary DATA_DIR seeded from ai/seed/ exactly the way a deleted ai/data/ is recreated
    (core/bootstrap.py: ensure_data), a freshly built index ("kb" collection as JSON + the knowledge graph),
    a known service token (tests/test_agent_api.py sends it) and clean caches. The temp directory is deleted
    after the session.

Used by
    pytest (automatically, for every test in tests/).

Uses
    core/__init__.py (reset_all), core/bootstrap.py (ensure_data, ingest).
"""
import os  # set environment variables
import shutil  # copy and delete directories
import tempfile  # temporary data directory
from pathlib import Path  # paths

import pytest  # fixtures

ROOT = Path(__file__).resolve().parent.parent  # the ai/ service folder
# used here by offline_env and at module level
DATA = Path(tempfile.mkdtemp(prefix="k1-test-data-"))  # throw-away data dir for this test session
os.environ.update({  # real env vars win over .env, so this pins the offline profile
    # offline: local mode, fake LLM, hash embeddings (no model service needed), 384-dim vectors
    "ENV": "local", "LLM_PROVIDER": "fake", "LLM_API_KEY": "", "EMBEDDING_PROVIDER": "hash", "EMBEDDING_DIM": "384",
    # JSON vectors, no stored graph state, audit in a file, knowledge graph on
    "VECTOR_BACKEND": "json", "CHECKPOINTER": "memory", "AUDIT_BACKEND": "file", "GRAPHRAG": "true",
    # the default chunking and retrieval; multi-query off for speed
    "CHUNK_STRATEGY": "markdown", "RETRIEVAL_MODE": "hybrid", "RERANKER": "lexical", "MULTI_QUERY": "false",
    # lexical citation check, rule-based injection scan, semantic cache on
    "CITATION_VALIDATOR": "lexical", "INJECTION_DETECTOR": "rules", "SEMANTIC_CACHE": "true",
    "DATA_DIR": str(DATA), "VECTOR_DIR": str(DATA / "vectors"),  # a temporary data folder, so tests never touch ai/data
    "AGENT_SERVICE_TOKEN": "test-service-token", "LOG_LEVEL": "WARNING",  # agent_api: shared secret, quiet logs
    "FOLDER_CHECK_SECONDS": "0",  # no background data check unless a test starts one (requests still check)
})


@pytest.fixture(scope="session", autouse=True)  # runs once, before the first test, for every test
def offline_env():  # autouse fixture: every test runs with the offline settings above
    from core import reset_all  # cache reset helper

    reset_all()  # drop anything cached before the env vars were set
    from core.bootstrap import ensure_data, ingest  # seed the temp data dir, then build the index

    ensure_data()  # copy ai/seed/ into the temp DATA_DIR (README, users.json, revoked_docs.json, corpus/*.md)
    ingest(force=True)  # build DATA/vectors/kb.json (hash embeddings) and DATA/graph/kb.json
    yield DATA  # tests run here
    shutil.rmtree(DATA, ignore_errors=True)  # clean up the temp directory
