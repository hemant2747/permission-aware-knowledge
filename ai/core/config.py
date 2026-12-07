"""core/config.py - every setting of the K1 agent service, read from environment variables and .env.

Purpose
    One typed place for configuration. Nothing else in the code base reads os.environ; every
    module calls get_settings(). The switches you will use most:

        LLM_PROVIDER        fake | ollama | openai | azure_openai | anthropic | openai_compatible
        EMBEDDING_PROVIDER  hash | ollama | openai | azure_openai | sentence_transformers
        VECTOR_BACKEND      json (files in data/vectors/) | mongo (MongoDB vector search)
        RETRIEVAL_MODE      dense | bm25 | hybrid      (hybrid = dense + BM25 fused with RRF)
        RERANKER            none | lexical | cross_encoder
        CITATION_VALIDATOR  lexical | nli | llm        (how "does this chunk support this sentence?" is decided)
        CHECKPOINTER        memory | sqlite | mongo    (LangGraph state per question)
        AUDIT_BACKEND       file | mongo               (hash-chained audit log)

Outcome
    get_settings() returns one cached Settings object. Invalid values (LLM_PROVIDER=olama) or
    missing keys (LLM_PROVIDER=openai without LLM_API_KEY) fail at start-up with a clear message.
    Load order, highest wins: real environment variables > ai/.env (optional override) > the shared
    .env at the repository root > defaults written below. Variables meant for the backend or the
    frontend are ignored here (extra="ignore").

Used by
    Almost every module: core/*.py, core/vectorstore/*.py, k1/*.py, agent_api/*.py, scripts/*.py.

Uses
    pydantic-settings (reads .env), the .env file at the repository root (shared by ai/, backend/ and
    frontend/). Paths in this service's comments (core/..., k1/...) are relative to ai/.

Tested by
    tests/test_platform.py::test_provider_switches_validate_at_startup and every test (via tests/conftest.py).
"""
from __future__ import annotations  # allow "str | None" style annotations on Python 3.10

from functools import lru_cache  # caches get_settings() so .env is parsed once per process
from pathlib import Path  # file-system paths that work on Windows and Linux
from typing import Literal  # restricts a setting to a fixed set of allowed strings

from pydantic import field_validator, model_validator  # hooks that clean or check values after loading
from pydantic_settings import BaseSettings, SettingsConfigDict  # loads fields from env vars and .env

# used by core/bootstrap.py (_where); used here by Settings, Settings._anchor_relative_paths and at module level
ROOT = Path(__file__).resolve().parent.parent  # the ai/ service folder (core/config.py -> core -> ai)
# used here by Settings
REPO_ROOT = ROOT.parent  # the repository root, where the shared .env lives


class Settings(BaseSettings):  # used here by get_settings; tested in test_platform.py
    """All settings. Each field name maps to an UPPER_CASE environment variable (llm_provider -> LLM_PROVIDER)."""

    # shared repo .env first, then an optional ai/.env that overrides it; unknown variables are ignored
    model_config = SettingsConfigDict(env_file=(REPO_ROOT / ".env", ROOT / ".env"), env_file_encoding="utf-8",
                                      # settings the agent does not know (the backend's, the frontend's) are ignored, not an error
                                      extra="ignore")

    # ------------------------------------------------------------------ runtime
    env: Literal["local", "dev", "staging", "prod"] = "local"  # "local" = development defaults allowed
    log_level: str = "INFO"  # Python logging level of the agent service (core/logs.py)
    data_dir: Path = ROOT / "data"  # corpus copy, users, vectors, graph, audit log, checkpoints (ai/data)
    # how often (seconds) the agent service checks that data_dir is complete and recreates it from ai/seed/ if it was
    # deleted (agent_api/datawatch.py); it is also checked before every request. 0 = only at start-up and on requests
    folder_check_seconds: float = 5.0

    # ------------------------------------------------------------------ chat model (core/llm.py)
    llm_provider: Literal["fake", "ollama", "openai", "azure_openai", "anthropic", "openai_compatible"] = "fake"
    llm_model: str = "qwen3:8b"  # synthesis model: Ollama tag, OpenAI/Anthropic model id, or the local server's name
    llm_model_small: str = ""  # router / query rewriting / graph extraction model (cheap); empty = llm_model
    llm_model_judge: str = ""  # citation judge when CITATION_VALIDATOR=llm (strong); empty = llm_model
    llm_temperature: float = 0.0  # 0 = most deterministic answers (best for cited answers)
    llm_max_tokens: int = 800  # upper bound on the length of one model answer
    llm_timeout_s: float = 120.0  # seconds before a model call is abandoned
    llm_api_key: str = ""  # API key for openai / anthropic / azure_openai (empty for fake and ollama)
    llm_base_url: str = ""  # openai_compatible only: e.g. http://localhost:1234/v1 (LM Studio), :8000/v1 (vLLM)
    ollama_base_url: str = "http://localhost:11434"  # where Ollama listens (chat and embeddings)
    azure_openai_endpoint: str = ""  # https://<resource>.openai.azure.com
    azure_openai_deployment: str = ""  # Azure chat deployment name (falls back to llm_model when empty)
    azure_openai_api_version: str = "2024-10-21"  # Azure OpenAI REST API version
    azure_use_entra_auth: bool = False  # True = managed identity / az login instead of an API key

    # ------------------------------------------------------------------ embeddings (core/embeddings.py)
    embedding_provider: Literal["hash", "ollama", "openai", "azure_openai", "sentence_transformers"] = "hash"
    embedding_model: str = "nomic-embed-text"  # embedding model or Azure embedding deployment name
    embedding_dim: int = 384  # vector size; must match the model (nomic-embed-text 768, text-embedding-3-small 1536)
    embedding_api_key: str = ""  # optional separate key for embeddings; empty = reuse llm_api_key
    embedding_batch_size: int = 32  # texts sent per embedding request (fewer round trips)

    # ------------------------------------------------------------------ vector store (core/vectorstore/)
    vector_backend: Literal["json", "mongo"] = "json"  # json = files in data/vectors/; mongo = MongoDB collections
    vector_dir: Path = ROOT / "data" / "vectors"  # json backend: one <collection>.json file per collection
    mongo_uri: str = "mongodb://localhost:27017/?directConnection=true"  # MongoDB connection string
    mongo_db: str = "k1"  # database name for vectors, graph, audit and checkpoints
    # atlas  -> $vectorSearch (MongoDB Atlas, the mongodb-atlas-local Docker image, MongoDB 8.2+ with mongot)
    # client -> any MongoDB: metadata filter in MongoDB, exact cosine in Python (fine for small collections)
    mongo_vector_mode: Literal["atlas", "client"] = "atlas"
    mongo_vector_index: str = "vector_index"  # name of the Atlas vector search index
    # metadata fields the ACL filter uses; Atlas must know them to PRE-filter inside $vectorSearch
    mongo_filter_fields: str = "tenant,allowed_groups,sensitivity,department,doc_id,source"

    # ---------------------------------------------------------- chunking and retrieval (core/chunking.py, core/retrieval.py)
    chunk_strategy: Literal["fixed", "recursive", "markdown", "sentence_window", "semantic", "parent_child"] = "markdown"
    chunk_size: int = 180  # words per chunk (about 1.3 tokens per English word)
    chunk_overlap: int = 30  # words repeated between neighbouring chunks (fixed / recursive strategies)
    retrieval_mode: Literal["dense", "bm25", "hybrid"] = "hybrid"  # hybrid = dense + BM25, fused with RRF
    retrieval_top_k: int = 6  # chunks each department retriever returns
    reranker: Literal["none", "lexical", "cross_encoder"] = "lexical"  # reorders the fused candidates
    reranker_model: str = "BAAI/bge-reranker-base"  # RERANKER=cross_encoder only (needs the [hf] extra)
    multi_query: bool = False  # ask the small model for query variants and search each (more recall, more calls)
    graphrag: bool = True  # build the knowledge graph at ingest; used for overview / relationship questions
    # who extracts entities/relations: llm = LLM_MODEL_SMALL (one call per new or changed chunk, cached in
    # data/graph/kb.extractions.json); heuristic = capitalised phrases + co-occurrence (instant, cruder)
    graphrag_extractor: Literal["llm", "heuristic"] = "llm"

    # ------------------------------------------------------------------ safety (core/guardrails.py, k1/agents.py)
    injection_detector: Literal["rules", "hf"] = "rules"  # rules = regexes after normalisation; hf = + classifier
    injection_model: str = "protectai/deberta-v3-base-prompt-injection-v2"  # INJECTION_DETECTOR=hf only
    injection_threshold: float = 0.5  # prompt-injection score at or above which text is flagged
    citation_validator: Literal["lexical", "nli", "llm"] = "lexical"  # lexical = word overlap (offline)
    nli_model: str = "cross-encoder/nli-deberta-v3-base"  # CITATION_VALIDATOR=nli only (needs the [hf] extra)
    citation_min_support: float = 0.5  # a sentence is kept only if its cited chunk supports it at least this much

    # ------------------------------------------------------------------ cache, state, audit
    semantic_cache: bool = True  # reuse answers for near-identical questions WITHIN one permission scope
    semantic_cache_threshold: float = 0.95  # cosine similarity needed for a cache hit
    semantic_cache_ttl_s: int = 3600  # seconds an answer stays cached
    checkpointer: Literal["memory", "sqlite", "mongo"] = "memory"  # LangGraph checkpointer (core/checkpoint.py)
    audit_backend: Literal["file", "mongo"] = "file"  # hash-chained audit log destination (core/audit.py)

    # ------------------------------------------------------------------ agent service (agent_api/)
    agent_host: str = "127.0.0.1"  # bind address; loopback = only processes on this machine can call it
    agent_port: int = 8110  # port of the agent service (the backend's AGENT_URL points here)
    agent_service_token: str = ""  # shared secret: the backend sends it in X-Service-Token on every call

    # ------------------------------------------------------------------ observability (core/telemetry.py)
    otel_endpoint: str = ""  # OTLP gRPC endpoint for traces, e.g. http://localhost:4317; empty = off
    service_name: str = "k1-knowledge"  # service name shown in traces

    # run by pydantic every time Settings is built
    @field_validator("data_dir", "vector_dir")  # run for these two fields after they are read
    @classmethod  # pydantic passes the class, not an instance
    # -> the path anchored at ai/ when it was relative (DATA_DIR=data -> ai/data)
    def _anchor_relative_paths(cls, v: Path) -> Path:
        """DATA_DIR=data works from any working directory: relative paths are relative to the ai/ folder."""
        return v if v.is_absolute() else ROOT / v  # absolute paths are kept; relative ones are anchored at ROOT

    # run by pydantic every time Settings is built
    @model_validator(mode="after")  # run once all fields are loaded, so fields can be checked together
    # -> self, or a ValueError naming the missing setting (the service then refuses to start)
    def _check_provider_settings(self) -> "Settings":
        """Fail fast when a provider is selected without the settings it needs."""
        if self.llm_provider in ("openai", "anthropic") and not self.llm_api_key:  # hosted APIs need a key
            raise ValueError(f"LLM_PROVIDER={self.llm_provider} needs LLM_API_KEY")  # message names the missing setting
        if self.llm_provider == "azure_openai":  # Azure needs an endpoint and either a key or Entra auth
            if not self.azure_openai_endpoint:  # no endpoint
                raise ValueError("LLM_PROVIDER=azure_openai needs AZURE_OPENAI_ENDPOINT")  # stop at start-up
            if not (self.llm_api_key or self.azure_use_entra_auth):  # neither key nor Entra auth
                raise ValueError("azure_openai needs LLM_API_KEY or AZURE_USE_ENTRA_AUTH=true")  # stop at start-up
        if self.llm_provider == "openai_compatible" and not self.llm_base_url:  # local server needs its URL
            raise ValueError("LLM_PROVIDER=openai_compatible needs LLM_BASE_URL")  # stop at start-up
        if self.env != "local" and len(self.agent_service_token) < 16:  # shared environments need a real secret
            raise ValueError("AGENT_SERVICE_TOKEN must be set (16+ characters) outside ENV=local")  # stop at start-up
        return self  # validators must return the (possibly modified) object

    # ------------------------------------------------------------------ helpers
    # used by core/vectorstore/__init__.py (get_store)
    @property
    def filter_fields(self) -> list[str]:  # -> fields MongoDB filters on (used to build the $vectorSearch index)
        """MONGO_FILTER_FIELDS as a list: 'tenant,allowed_groups' -> ['tenant', 'allowed_groups']."""
        return [f.strip() for f in self.mongo_filter_fields.split(",") if f.strip()]  # trimmed, empty entries dropped

    # used by core/embeddings.py (get_embeddings)
    @property
    def embedding_key(self) -> str:  # -> the API key for embeddings (EMBEDDING_API_KEY, else LLM_API_KEY)
        """The key used for embedding APIs: EMBEDDING_API_KEY if set, otherwise LLM_API_KEY."""
        return self.embedding_api_key or self.llm_api_key  # fallback to the chat key

    # used by core/bootstrap.py (_knowledge_files, ingest); scripts/chunking_experiment.py (_sweep)
    @property
    def corpus_dir(self) -> Path:  # -> DATA_DIR/corpus: the documents to index
        """data/corpus: the Markdown documents (with ACL front matter) that are indexed."""
        return self.data_dir / "corpus"  # copied from ai/seed/corpus by core/bootstrap.py

    @property  # read like an attribute: settings.is_offline
    # -> True when nothing calls a model service (fake LLM + hash embeddings); not used by K1 itself (kept for tools)
    def is_offline(self) -> bool:
        """True when nothing needs the network: fake model, hash embeddings, JSON vectors."""
        # all three offline
        return self.llm_provider == "fake" and self.embedding_provider == "hash" and self.vector_backend == "json"

    # used by agent_api/main.py (create_app, ready); agent_api/routes.py (admin_stats); backend/app/main.py (lifespan, ready);
    #   k1/evaluate.py (evaluate); scripts/demo.py (main); scripts/doctor.py (main); tested in test_platform.py
    def describe(self) -> dict:
        """Safe summary for /ready and scripts/doctor.py. Never includes secrets (only whether a key is set)."""
        # model name to display
        model = {"fake": "heuristic", "azure_openai": self.azure_openai_deployment or self.llm_model}.get(self.llm_provider,
                                                                                                    # the model actually answering
                                                                                                    #   (LLM_MODEL)
                                                                                                    self.llm_model)
        emb_model = self.embedding_model if self.embedding_provider != "hash" else "feature-hash"  # hash has no model
        return {"llm": f"{self.llm_provider}:{model}",  # Azure shows the deployment name actually called
                # provider, model and vector length of the embeddings
                "embeddings": f"{self.embedding_provider}:{emb_model}:{self.embedding_dim}",
                # json, or mongo with its vector mode (atlas / local)
                "vector_backend": self.vector_backend + (f":{self.mongo_vector_mode}" if self.vector_backend == "mongo" else ""),
                # retrieval mode + reranker, and the chunking strategy
                "retrieval": f"{self.retrieval_mode}+{self.reranker}", "chunking": self.chunk_strategy,
                # how citations are checked and how injections are detected
                "citation_validator": self.citation_validator, "injection_detector": self.injection_detector,
                # GraphRAG extractor (llm / heuristic), or False when GRAPHRAG is off; semantic cache on/off
                "graphrag": f"{self.graphrag_extractor}" if self.graphrag else False, "semantic_cache": self.semantic_cache,
                "checkpointer": self.checkpointer, "audit": self.audit_backend,  # where graph states and audit entries are kept
                "api_key_set": bool(self.llm_api_key),  # only whether a key is set - never the key itself
                "service_token_set": bool(self.agent_service_token)}  # whether the backend secret is configured


# used by agent_api/__main__.py (main); agent_api/main.py (create_app, lifespan); agent_api/routes.py (_cache_lookup, _cache_put,
#   admin_eval_status); agent_api/security.py (require_service_token); core/audit.py (AuditLog.__init__); core/bootstrap.py
#   (_graph_file, _ingest_key, _knowledge_files); core/cache.py (SemanticCache.get, SemanticCache.put); core/checkpoint.py
#   (_build); core/embeddings.py (fingerprint, get_embeddings); core/graphrag.py (KnowledgeGraph._path, KnowledgeGraph.save,
#   _extraction_key); core/guardrails.py (_hf_classifier, rule_scan, scan_injection); core/ingest.py (ingest); core/llm.py
#   (get_chat_model, model_for); core/retrieval.py (Retriever.__init__); core/telemetry.py (setup_tracing); k1/acl.py
#   (revoked_docs, users); k1/agents.py (_nli_model, _support, acl_recheck); k1/evaluate.py (evaluate); k1/graph.py (get_graph);
#   scripts/chunking_experiment.py (_sweep); scripts/demo.py (main); scripts/doctor.py (main); tested in test_k1.py,
#   test_platform.py
@lru_cache(maxsize=1)  # build Settings once; later calls return the same object (cleared by core.reset_all())
def get_settings() -> Settings:  # -> the one Settings object of this process (read once from env + .env; reset_all() forgets it)
    """The one way the rest of the code reads configuration."""
    return Settings()  # reads environment variables and .env, validates, returns the object
