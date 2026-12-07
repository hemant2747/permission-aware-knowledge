"""core/embeddings.py - embedding factory: switch with EMBEDDING_PROVIDER / EMBEDDING_MODEL / EMBEDDING_DIM.

Purpose
    Turn text into vectors for the vector store, with one interface (LangChain Embeddings) for:

        hash                   offline feature hashing (lexical, deterministic, no download) - tests and CI
        ollama                 local model through Ollama (nomic-embed-text = 768 dims, mxbai-embed-large = 1024)
        openai                 OpenAI (text-embedding-3-small/large; EMBEDDING_DIM can shorten the vector)
        azure_openai           Azure OpenAI embedding deployment (EMBEDDING_MODEL = deployment name)
        sentence_transformers  any Hugging Face model on CPU/GPU, no server

Outcome
    get_embeddings().embed_documents(texts) -> list of L2-normalised vectors (one per text)
    get_embeddings().embed_query(text)      -> one L2-normalised vector
    fingerprint()                           -> "provider:model:dim", stored with every collection

Three production lessons built in
    * query/document prefixes per model family (nomic, e5, bge) - forgetting them costs recall silently;
    * every vector is L2-normalised, so cosine similarity is a plain dot product;
    * fingerprint() identifies the vector space; the stores refuse to mix vectors from two models.

Used by
    core/vectorstore/__init__.py (fingerprint), core/vectorstore/retriever.py (embed_query),
    core/ingest.py, core/retrieval.py, core/graphrag.py, k1/agents.py, agent_api/routes.py (cache), scripts/doctor.py, tests.

Uses
    core/config.py, core/text.py (tokenize for hash features), numpy, langchain-core;
    optional: langchain-ollama, langchain-openai, sentence-transformers.
"""
from __future__ import annotations  # postponed annotations

import hashlib  # blake2b: a stable hash (Python's hash() changes between processes)
import math  # sqrt for normalisation
from functools import lru_cache  # build the embeddings object once

import numpy as np  # fast vector maths
from langchain_core.embeddings import Embeddings  # LangChain's embedding interface (embed_documents / embed_query)

from .config import get_settings  # provider, model, dimension, keys
from .text import tokenize  # word tokens used as hash features

# Known prefix conventions: model family -> (query prefix, document prefix)
_PREFIXES: dict[str, tuple[str, str]] = {  # used here by _auto_prefixes
    "nomic": ("search_query: ", "search_document: "),  # nomic-embed-text was trained with these
    "e5": ("query: ", "passage: "),  # intfloat/e5-* models
    "bge": ("Represent this sentence for searching relevant passages: ", ""),  # BAAI bge v1.5 (queries only)
    "mxbai": ("Represent this sentence for searching relevant passages: ", ""),  # mixedbread mxbai-embed-large
}


class HashEmbeddings(Embeddings):  # used here by get_embeddings; tested in test_platform.py
    """Offline embeddings with the hashing trick.

    Word unigrams, bigrams and character trigrams are hashed (blake2b, stable across processes) into
    ``dim`` buckets with a +1/-1 sign. Documents that share vocabulary end up close. Not semantic
    ("car" is not near "automobile"), but every pipeline and test runs with zero downloads.
    """

    # used here by get_embeddings; tested in test_platform.py
    def __init__(self, dim: int = 384):  # dim = vector length
        self.dim = dim  # number of buckets = vector length

    def _features(self, text: str):  # used here by HashEmbeddings._embed
        """Yield (feature, weight) pairs for a text."""
        toks = tokenize(text)  # normalised content words
        for t in toks:  # single words
            yield "w:" + t, 1.0  # each word, full weight
        for a, b in zip(toks, toks[1:]):  # neighbouring word pairs
            yield f"b:{a}_{b}", 0.7  # bigrams capture short phrases ("token replay")
        for t in toks:  # character trigrams of each word
            padded = f"#{t}#"  # mark word boundaries
            for i in range(len(padded) - 2):  # every 3-character window
                yield "c:" + padded[i: i + 3], 0.25  # character trigrams tolerate small spelling differences

    def _embed(self, text: str) -> list[float]:  # used here by HashEmbeddings.embed_documents, HashEmbeddings.embed_query
        """Hash all features of one text into a normalised vector."""
        v = np.zeros(self.dim, dtype=np.float32)  # start with an all-zero vector
        for feat, w in self._features(text):  # each feature and its weight
            h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "little")  # 64-bit hash
            v[h % self.dim] += w if (h >> 63) & 1 else -w  # bucket = hash mod dim; sign = top bit of the hash
        n = float(np.linalg.norm(v))  # vector length
        return (v / n).tolist() if n > 0 else v.tolist()  # L2-normalise (empty text stays all zeros)

    # used by core/graphrag.py (KnowledgeGraph.link_entities); core/ingest.py (ingest); used here by
    #   PrefixedEmbeddings.embed_documents; tested in test_platform.py
    def embed_documents(self, texts: list[str]) -> list[list[float]]:  # LangChain interface: many texts
        return [self._embed(t) for t in texts]  # one vector per document

    # used by agent_api/routes.py (_cache_lookup); core/graphrag.py (KnowledgeGraph.link_entities); core/retrieval.py
    #   (Retriever.retrieve); k1/agents.py (deny_probe); scripts/doctor.py (embeddings_ok); used here by
    #   PrefixedEmbeddings.embed_query; tested in test_platform.py
    def embed_query(self, text: str) -> list[float]:  # LangChain interface: one query
        return self._embed(text)  # queries and documents are embedded the same way here


class PrefixedEmbeddings(Embeddings):  # used here by get_embeddings
    """Wraps a real embedding model: adds model-specific prefixes, batches requests, L2-normalises output."""

    # wrap a provider's embeddings
    # used here by get_embeddings
    def __init__(self, inner: Embeddings, query_prefix: str = "", doc_prefix: str = "", batch_size: int = 32):
        self.inner, self.qp, self.dp, self.bs = inner, query_prefix, doc_prefix, batch_size  # wrapped model + options

    # used here by PrefixedEmbeddings.embed_documents, PrefixedEmbeddings.embed_query
    @staticmethod
    # -> every vector scaled to length 1 (cosine = dot product in every store)
    def _norm(vecs: list[list[float]]) -> list[list[float]]:
        """L2-normalise each vector so cosine similarity equals the dot product."""
        out = []  # normalised vectors
        for v in vecs:  # each vector
            n = math.sqrt(sum(x * x for x in v)) or 1.0  # length (avoid dividing by zero)
            out.append([x / n for x in v])  # divide by the length
        return out  # all normalised

    # used by core/graphrag.py (KnowledgeGraph.link_entities); core/ingest.py (ingest); tested in test_platform.py
    def embed_documents(self, texts: list[str]) -> list[list[float]]:  # documents get the document prefix
        vecs: list[list[float]] = []  # collected vectors
        for i in range(0, len(texts), self.bs):  # send texts in batches of batch_size
            vecs.extend(self.inner.embed_documents([self.dp + t for t in texts[i: i + self.bs]]))  # add doc prefix
        return self._norm(vecs)  # normalised document vectors

    # used by agent_api/routes.py (_cache_lookup); core/graphrag.py (KnowledgeGraph.link_entities); core/retrieval.py
    #   (Retriever.retrieve); k1/agents.py (deny_probe); scripts/doctor.py (embeddings_ok); tested in test_platform.py
    def embed_query(self, text: str) -> list[float]:  # queries get the query prefix
        return self._norm([self.inner.embed_query(self.qp + text)])[0]  # add query prefix, normalise


class _SentenceTransformers(Embeddings):  # used here by get_embeddings
    """Direct sentence-transformers wrapper (runs the model in this process; no server needed)."""

    # used here by get_embeddings
    def __init__(self, model: str):  # load a Hugging Face model
        from sentence_transformers import SentenceTransformer  # [hf] extra; imported only when selected

        self.model = SentenceTransformer(model)  # downloads the model on first use

    # used by core/graphrag.py (KnowledgeGraph.link_entities); core/ingest.py (ingest); used here by
    #   PrefixedEmbeddings.embed_documents, _SentenceTransformers.embed_query; tested in test_platform.py
    def embed_documents(self, texts):  # batch encode, already normalised
        return self.model.encode(texts, normalize_embeddings=True, convert_to_numpy=True).tolist()  # NumPy array -> lists

    # used by agent_api/routes.py (_cache_lookup); core/graphrag.py (KnowledgeGraph.link_entities); core/retrieval.py
    #   (Retriever.retrieve); k1/agents.py (deny_probe); scripts/doctor.py (embeddings_ok); used here by
    #   PrefixedEmbeddings.embed_query; tested in test_platform.py
    def embed_query(self, text):  # a single query
        return self.embed_documents([text])[0]  # first (only) vector


def _auto_prefixes(model: str) -> tuple[str, str]:  # used here by get_embeddings
    """Pick (query prefix, document prefix) from the model name; ('', '') for unknown families."""
    m = model.lower()  # case-insensitive match
    for family, pref in _PREFIXES.items():  # known families
        if family in m:  # e.g. "nomic" in "nomic-embed-text"
            return pref  # prefixes for this family
    return "", ""  # no prefixes


# used by agent_api/routes.py (_cache_lookup); core/graphrag.py (KnowledgeGraph.link_entities); core/ingest.py (ingest);
#   core/retrieval.py (Retriever.__init__); k1/agents.py (deny_probe); scripts/doctor.py (embeddings_ok); tested in
#   test_platform.py
@lru_cache(maxsize=1)  # one embeddings object per process (cleared by core.reset_all())
def get_embeddings() -> Embeddings:  # -> the Embeddings object for EMBEDDING_PROVIDER (cached; reset by reset_all)
    """Build the embedding model selected by EMBEDDING_PROVIDER."""
    s = get_settings()  # current configuration
    p = s.embedding_provider  # which provider
    if p == "hash":  # offline
        return HashEmbeddings(s.embedding_dim)  # offline: no prefixes or wrapper needed
    if p == "ollama":  # local Ollama
        from langchain_ollama import OllamaEmbeddings  # [ollama] extra

        inner: Embeddings = OllamaEmbeddings(model=s.embedding_model, base_url=s.ollama_base_url)  # Ollama embedding model
    elif p == "openai":  # OpenAI
        from langchain_openai import OpenAIEmbeddings  # [openai] extra

        # "dimensions" asks text-embedding-3-* for a shorter vector (Matryoshka truncation)
        inner = OpenAIEmbeddings(model=s.embedding_model, dimensions=s.embedding_dim, api_key=s.embedding_key or None)
    elif p == "azure_openai":  # Azure OpenAI
        from langchain_openai import AzureOpenAIEmbeddings  # [openai] extra

        # embedding deployment
        inner = AzureOpenAIEmbeddings(azure_endpoint=s.azure_openai_endpoint, azure_deployment=s.embedding_model,
                                      # Azure OpenAI: API version and key (Entra auth when the key is empty)
                                      api_version=s.azure_openai_api_version, api_key=s.embedding_key or None,
                                      # text-embedding-3 models can return shorter vectors: EMBEDDING_DIM
                                      dimensions=s.embedding_dim)
    elif p == "sentence_transformers":  # local Hugging Face model
        inner = _SentenceTransformers(s.embedding_model)  # runs in this process
    else:  # pragma: no cover - rejected earlier by the Literal type
        raise ValueError(p)  # rejected by config already
    qp, dp = _auto_prefixes(s.embedding_model)  # correct prefixes for the model family
    return PrefixedEmbeddings(inner, qp, dp, s.embedding_batch_size)  # wrap with prefixes, batching, normalisation


def cosine(a: list[float], b: list[float]) -> float:  # used by core/graphrag.py (KnowledgeGraph.link_entities)
    """Cosine similarity of two vectors (core/graphrag.py ranks entities with it)."""
    va, vb = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)  # as NumPy arrays
    return float(va @ vb / ((np.linalg.norm(va) * np.linalg.norm(vb)) or 1.0))  # 0 for zero vectors


# used by core/bootstrap.py (_ingest_key, ensure_ready, ingest); scripts/doctor.py (main); scripts/ingest_knowledge.py
def fingerprint() -> str:
    """Identifies the vector space, e.g. 'ollama:nomic-embed-text:768'. If it changes, re-ingest the collections."""
    s = get_settings()  # current configuration
    model = "feature-hash-v1" if s.embedding_provider == "hash" else s.embedding_model  # hash has no model name
    return f"{s.embedding_provider}:{model}:{s.embedding_dim}"  # e.g. 'ollama:nomic-embed-text:768'
