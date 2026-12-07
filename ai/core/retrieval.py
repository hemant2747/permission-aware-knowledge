"""core/retrieval.py - hybrid retrieval: dense + BM25 -> Reciprocal Rank Fusion -> rerank -> MMR.

Purpose
    Dense vectors capture meaning ("time off after a baby" ~ "parental leave") but are weak on exact tokens
    (deal codes, error codes, names); BM25 is the opposite. RRF fuses RANKS, not scores, so a cosine of 0.71
    never has to be calibrated against a BM25 score of 13.2.

        query --(optional multi-query / HyDE)--> dense top-N  \\
                                                 BM25  top-N  --> RRF --> rerank --> MMR --> top-k

    Every stage receives the same ACL filter: forbidden chunks never enter any candidate list (PRE-filtering),
    so they cannot leak through scores, result counts, caches or reranker prompts.

Outcome
    Retriever("kb").retrieve("parental leave", filter=acl_filter(user)) -> [Hit(record, score, "fused"), ...]
    BM25Index / bm25_for(store)  - inverted index, rebuilt automatically when the store version changes
    rrf(lists), lexical_rerank(q, hits), cross_encoder_rerank(q, hits, model), mmr(qvec, hits, k)

Used by
    k1/agents.py (retrieve_source), scripts/demo.py, tests/test_platform.py.

Uses
    core/config.py (RETRIEVAL_MODE, RETRIEVAL_TOP_K, RERANKER, MULTI_QUERY), core/embeddings.py,
    core/vectorstore (get_store, match_filter), core/text.py, core/llm.py (multi-query / HyDE prompts);
    sentence-transformers only when RERANKER=cross_encoder.
"""
from __future__ import annotations  # postponed annotations

import json  # filter -> cache key
import math  # log for IDF
import threading  # one BM25 build at a time
from collections import Counter, defaultdict  # term frequencies, postings
from functools import lru_cache  # load the cross-encoder once

import numpy as np  # vectorised scoring
from pydantic import BaseModel  # schema of the multi-query answer

from .config import get_settings  # retrieval settings
from .embeddings import get_embeddings  # query vectors
from .llm import ask, ask_json, heuristic, last_user_text  # query rewriting prompts
from .text import STOPWORDS, overlap_score, tokenize  # tokens and the lexical score
from .vectorstore import Hit, VectorStore, get_store, match_filter  # storage contract


# --------------------------------------------------------------------------- #
# BM25                                                                          #
# --------------------------------------------------------------------------- #
class BM25Index:  # used here by bm25_for and at module level
    """Okapi BM25 (k1=1.5, b=0.75) over an inverted index, scored with NumPy.

    Only documents containing a query term are touched (postings lists) and ACL masks are cached per filter,
    so query cost follows the postings of the query terms, not the corpus size (the guide measured 259 ms ->
    0.23 ms at 100k chunks after introducing the inverted index).
    """

    def __init__(self, store: VectorStore, k1: float = 1.5, b: float = 0.75):  # used here by bm25_for and at module level
        self.k1, self.b = k1, b  # term-frequency saturation and length normalisation
        self.records = list(store.iter_records())  # snapshot of every chunk
        postings: dict[str, tuple[list[int], list[int]]] = defaultdict(lambda: ([], []))  # term -> (rows, tfs)
        lens = np.zeros(len(self.records), dtype=np.float32)  # document lengths in tokens
        for i, r in enumerate(self.records):  # each chunk
            tf = Counter(tokenize(r.text))  # term frequencies
            lens[i] = sum(tf.values())  # length
            for t, f in tf.items():  # each term
                postings[t][0].append(i)  # row
                postings[t][1].append(f)  # frequency
        self.lens = lens  # per-document lengths
        self.avgdl = float(lens.mean()) if len(lens) else 0.0  # average length
        n = len(self.records)  # corpus size
        self.post = {t: (np.asarray(ix, dtype=np.int32), np.asarray(fs, dtype=np.float32))  # NumPy postings
                     for t, (ix, fs) in postings.items()}  # per term: document positions and term frequencies
        self.idf = {t: math.log(1 + (n - len(ix) + 0.5) / (len(ix) + 0.5))  # rare terms weigh more
                    for t, (ix, _) in self.post.items()}  # per term: inverse document frequency (rare terms count more)
        self._masks: dict[str, np.ndarray] = {}  # filter -> allowed rows

    def _mask(self, flt: dict) -> np.ndarray:  # used here by BM25Index.search
        """Rows allowed by the filter (cached: users share a handful of permission scopes)."""
        key = json.dumps(flt, sort_keys=True, default=str)  # stable key
        if key not in self._masks:  # first time for this filter
            if len(self._masks) > 256:  # bound memory
                self._masks.clear()  # start over
            # which records pass this filter, computed once per filter and cached
            self._masks[key] = np.fromiter((match_filter(r.metadata, flt) for r in self.records), bool,
                                           len(self.records))  # evaluate once
        return self._masks[key]  # cached

    # -> the k best keyword hits among the records allowed by filter
    def search(self, query: str, k: int, filter: dict | None = None) -> list[Hit]:
        """Top-k chunks by BM25 among those the filter allows."""
        scores = np.zeros(len(self.records), dtype=np.float64)  # one score per chunk
        for t in tokenize(query):  # each query term
            if t not in self.post:  # term never occurs
                continue  # contributes nothing
            ix, f = self.post[t]  # rows and frequencies
            denom = f + self.k1 * (1 - self.b + self.b * self.lens[ix] / (self.avgdl or 1))  # length-normalised tf
            scores[ix] += self.idf[t] * f * (self.k1 + 1) / denom  # BM25 contribution
        if filter:  # PRE-filter: forbidden chunks can never rank
            scores[~self._mask(filter)] = 0.0  # zeroed before ranking
        cand = np.nonzero(scores > 0)[0]  # chunks with at least one query term
        if cand.size == 0:  # no lexical match
            return []  # nothing
        top = cand[np.argsort(-scores[cand], kind="stable")[:k]]  # best first
        return [Hit(self.records[i], float(scores[i]), "bm25") for i in top]  # hits


# used here by bm25_for, reset_bm25
_BM25: dict[tuple[str, int], BM25Index] = {}  # (collection, store version) -> index
# used here by bm25_for
_BM25_LOCK = threading.Lock()  # parallel department retrievers must not build it several times


def bm25_for(store: VectorStore) -> BM25Index:  # used here by Retriever.retrieve
    """The BM25 index of a store, rebuilt automatically after any write (the key includes store.version)."""
    key = (store.collection, store.version)  # changes after every ingest
    idx = _BM25.get(key)  # built already?
    if idx is None:  # no
        with _BM25_LOCK:  # one builder
            idx = _BM25.get(key)  # another thread may have built it meanwhile
            if idx is None:  # still missing
                for old in [k for k in _BM25 if k[0] == store.collection]:  # older versions of this collection
                    del _BM25[old]  # free them
                idx = _BM25[key] = BM25Index(store)  # build
    return idx  # ready


def reset_bm25() -> None:  # used by core/bootstrap.py (heal)
    """Forget built indexes (core.reset_all(); the data folder was recreated)."""
    _BM25.clear()  # rebuilt on next use


# --------------------------------------------------------------------------- #
# Fusion, reranking, diversification                                            #
# --------------------------------------------------------------------------- #
def rrf(result_lists: list[list[Hit]], k: int = 60) -> list[Hit]:  # used here by Retriever.retrieve; tested in test_platform.py
    """Reciprocal Rank Fusion: score(d) = sum over lists of 1 / (k + rank(d))."""
    scores: dict[str, float] = defaultdict(float)  # chunk id -> fused score
    best: dict[str, Hit] = {}  # chunk id -> a hit carrying its record (prefer one with a vector, for MMR)
    for hits in result_lists:  # each ranked list
        for rank, h in enumerate(hits, start=1):  # rank 1 = best
            scores[h.record.id] += 1.0 / (k + rank)  # rank-based, calibration-free
            if h.record.id not in best or (best[h.record.id].record.vector is None and h.record.vector):  # keep vectors
                best[h.record.id] = h  # remember
    fused = sorted(scores, key=lambda i: -scores[i])  # best fused score first
    return [Hit(best[i].record, scores[i], "fused") for i in fused]  # fused hits


def lexical_rerank(query: str, hits: list[Hit]) -> list[Hit]:  # used here by Retriever.retrieve
    """Cheap reranker: query-term coverage of the chunk, blended with its incoming rank."""
    out = []  # rescored hits
    for rank, h in enumerate(hits):  # incoming order
        cov = overlap_score(query, h.record.text)  # share of the question's words found in the chunk
        out.append(Hit(h.record, 0.7 * cov + 0.3 / (1 + rank), h.source))  # coverage dominates, rank breaks ties
    return sorted(out, key=lambda h: -h.score)  # best first


# used here by cross_encoder_rerank
@lru_cache(maxsize=1)  # the model is large: load once
def _cross_encoder(model: str):  # -> a cross-encoder reranker (loaded once, only with RERANKER=cross_encoder)
    """sentence-transformers CrossEncoder (RERANKER=cross_encoder, [hf] extra)."""
    from sentence_transformers import CrossEncoder  # imported lazily

    return CrossEncoder(model, max_length=512)  # e.g. BAAI/bge-reranker-base


def cross_encoder_rerank(query: str, hits: list[Hit], model: str) -> list[Hit]:  # used here by Retriever.retrieve
    """Joint query-passage scoring: 10-30x slower than bi-encoders, so only on the fused top-N."""
    if not hits:  # nothing to score
        return hits  # unchanged
    scores = _cross_encoder(model).predict([(query, h.record.text) for h in hits])  # one score per pair
    return [Hit(h.record, float(s), h.source) for s, h in sorted(zip(scores, hits), key=lambda x: -x[0])]  # best first


def mmr(query_vec: list[float], hits: list[Hit], k: int, lam: float = 0.7) -> list[Hit]:  # used here by Retriever.retrieve
    """Maximal Marginal Relevance: pick relevant chunks that are not near-duplicates of chunks already picked."""
    cands = [h for h in hits if h.record.vector is not None]  # MMR needs vectors
    if len(cands) <= k or not cands:  # nothing to choose between
        return hits[:k]  # keep the order
    q = np.asarray(query_vec, dtype=np.float32)  # query
    V = np.asarray([h.record.vector for h in cands], dtype=np.float32)  # candidate vectors
    V /= np.linalg.norm(V, axis=1, keepdims=True) + 1e-9  # normalise
    rel = V @ (q / (np.linalg.norm(q) or 1))  # relevance to the query
    picked: list[int] = []  # chosen rows
    while len(picked) < k:  # until k are chosen
        best, best_score = -1, -1e9  # best candidate this round
        for i in range(len(cands)):  # each candidate
            if i in picked:  # already chosen
                continue  # skip
            red = max((float(V[i] @ V[j]) for j in picked), default=0.0)  # similarity to the closest pick
            s = lam * rel[i] - (1 - lam) * red  # relevance minus redundancy
            if s > best_score:  # better
                best, best_score = i, s  # remember
        picked.append(best)  # choose it
    return [cands[i] for i in picked]  # diversified top-k


# --------------------------------------------------------------------------- #
# Query transformation                                                          #
# --------------------------------------------------------------------------- #
class QueryVariants(BaseModel):  # used here by multi_query
    """Answer schema of the multi-query prompt."""

    queries: list[str]  # alternative phrasings


# used here by multi_query
MULTI_QUERY_SYS = """Rewrite the user's question into 3 different search queries that would find the answer in a
company knowledge base. Use synonyms and expand acronyms. Return JSON {"queries": [...]}."""  # end of the multi-query prompt


@heuristic("multi_query")  # offline answer for the query rewriter
def _mq_offline(messages):  # -> the question plus a variant with acronyms expanded
    """Offline: the question itself plus its content words."""
    q = last_user_text(messages)  # the question
    kw = " ".join(t for t in q.lower().split() if t.strip("?.,") not in STOPWORDS)  # content words only
    return {"queries": [q, kw]}  # two variants


def multi_query(question: str) -> list[str]:  # used here by Retriever.retrieve
    """The question plus up to 3 rewrites; any model failure falls back to the question alone."""
    try:  # the small model may fail or time out
        out = ask_json("multi_query", MULTI_QUERY_SYS, question, QueryVariants, role="small")  # rewrites
        return list(dict.fromkeys([question, *out.queries]))[:4]  # unique, original first
    except Exception:  # never block retrieval on rewriting
        return [question]  # just the question


# used here by hyde
HYDE_SYS = ("Write a short passage (3-4 sentences) that would plausibly answer the question, as it might appear "
            "in a company policy document.")  # end of the hypothetical-answer prompt


@heuristic("hyde")  # offline answer for HyDE
def _hyde_offline(messages):  # -> a hypothetical answer made from the question's words
    """Offline: the 'hypothetical document' is the question itself."""
    return last_user_text(messages)  # no invention offline


# -> a hypothetical answer to embed instead of the question (HyDE); a library option K1's graph does not use
def hyde(question: str) -> str:
    """Hypothetical Document Embeddings: embed a plausible answer instead of the question."""
    return ask("hyde", HYDE_SYS, question, role="small")  # a fake passage to embed


# --------------------------------------------------------------------------- #
# The retriever                                                                 #
# --------------------------------------------------------------------------- #
class Retriever:  # used by k1/agents.py (retrieve_source); scripts/chunking_experiment.py (_sweep); tested in test_platform.py
    """Configured retrieval pipeline over one collection."""

    # used by k1/agents.py (retrieve_source); scripts/chunking_experiment.py (_sweep); tested in test_platform.py
    def __init__(self, collection: str = "kb", *, mode: str | None = None, top_k: int | None = None,
                 # reranker: lexical / cross_encoder / none; multi-query and MMR switches (default from the settings)
                 reranker: str | None = None, use_multi_query: bool | None = None, use_mmr: bool = True):
        s = get_settings()  # defaults come from .env
        self.store = get_store(collection)  # JSON file or MongoDB
        self.emb = get_embeddings()  # query vectors
        self.mode = mode or s.retrieval_mode  # dense | bm25 | hybrid
        self.k = top_k or s.retrieval_top_k  # chunks returned
        self.reranker = reranker or s.reranker  # none | lexical | cross_encoder
        self.reranker_model = s.reranker_model  # cross-encoder model name
        self.use_multi_query = s.multi_query if use_multi_query is None else use_multi_query  # rewrites on/off
        self.use_mmr = use_mmr  # diversification on/off

    # used by k1/agents.py (retrieve_source); scripts/chunking_experiment.py (_sweep); tested in test_platform.py
    def retrieve(self, query: str, filter: dict | None = None, k: int | None = None) -> list[Hit]:
        """Top-k chunks for the query among those the filter allows (the filter reaches EVERY stage)."""
        k = k or self.k  # final count
        n = k * 4  # over-fetch: fusion and reranking need a candidate pool larger than k
        queries = multi_query(query) if self.use_multi_query else [query]  # one or more phrasings
        lists: list[list[Hit]] = []  # ranked lists to fuse
        qvec = self.emb.embed_query(query)  # vector of the original question
        for q in queries:  # each phrasing
            if self.mode in ("dense", "hybrid"):  # vector search (pre-filtered inside the store)
                vec = qvec if q == query else self.emb.embed_query(q)  # reuse the original vector
                lists.append(self.store.search(vec, n, filter))  # dense candidates
            if self.mode in ("bm25", "hybrid"):  # keyword search (pre-filtered before ranking)
                lists.append(bm25_for(self.store).search(q, n, filter))  # lexical candidates
        hits = rrf(lists) if len(lists) > 1 else (lists[0] if lists else [])  # fuse when there are several lists
        hits = hits[:k * 3]  # pool for reranking
        if self.reranker == "lexical":  # cheap coverage reranker
            hits = lexical_rerank(query, hits)  # lexical reranker: word overlap with the question
        elif self.reranker == "cross_encoder":  # strong, slower
            # cross-encoder reranker: a model scores (question, passage) pairs
            hits = cross_encoder_rerank(query, hits, self.reranker_model)
        if self.use_mmr and k > 1:  # keep the best hit, diversify the rest
            head = hits[:1]  # the top hit stays first
            tail = mmr(qvec, hits[1:], k - 1)  # diversified remainder
            hits = head + [h for h in tail if h.record.id not in {x.record.id for x in head}]  # no duplicates
        return hits[:k]  # final top-k
