"""scripts/chunking_experiment.py - compare chunking strategies on the K1 corpus (retrieval only, no LLM).

Purpose
    Chunking decides what the retriever can find. This sweep indexes the corpus once per strategy (fixed,
    recursive, markdown, sentence_window, semantic, parent_child) into throw-away collections in a temporary
    folder, then asks every QA question of k1/evaluate.py as its user - WITH the user's ACL filter, like the real
    graph - and measures:
        recall@k      share of questions whose expected document is among the top-k chunks
        fact_in_ctx   share of questions whose key fact appears verbatim in the retrieved text
        chunks / avg_words / max_words   index size and chunk length (prompt cost)
    Your ai/data/ index is not touched; the temporary folder is deleted at the end. The sample corpus is small, so
    the default budget finds everything with every strategy - --k 1 shows the differences.

Outcome
    A table on stdout, e.g.
        strategy          chunks  avg_words  max_words  recall@k  fact_in_ctx  index_s
        markdown              39       38.4         86      1.00         1.00     0.05

Usage (from ai/)
    python -m scripts.chunking_experiment            # top-k = RETRIEVAL_TOP_K
    python -m scripts.chunking_experiment --k 1      # a strict budget: differences show

Used by
    You (choosing CHUNK_STRATEGY / CHUNK_SIZE for your corpus).
"""
from __future__ import annotations  # postponed annotations

import argparse  # --k
import os  # point VECTOR_DIR at a temporary folder
import shutil  # delete the temporary folder
import tempfile  # throw-away vector folder
import time  # index timing

# used here by _sweep
STRATEGIES = ["fixed", "recursive", "markdown", "sentence_window", "semantic", "parent_child"]  # core/chunking.py


def main() -> None:  # used here by  and at module level
    """Index once per strategy and score retrieval."""
    ap = argparse.ArgumentParser(description="Chunking strategy sweep")  # parser
    ap.add_argument("--k", type=int, default=0, help="chunks per question (default RETRIEVAL_TOP_K)")  # budget
    args = ap.parse_args()  # parse
    tmp = tempfile.mkdtemp(prefix="k1-chunking-")  # throw-away folder
    os.environ["VECTOR_BACKEND"] = "json"  # experiment collections are files, whatever .env says
    os.environ["VECTOR_DIR"] = tmp  # ... in the temporary folder
    os.environ["GRAPHRAG"] = "false"  # no graph needed here
    try:  # always delete the temporary folder
        _sweep(args.k)  # run
    finally:  # also after an error or Ctrl+C
        shutil.rmtree(tmp, ignore_errors=True)  # throw-away collections


def _sweep(k_arg: int) -> None:  # used here by main
    """Index once per strategy and print one row each."""

    from core import reset_all  # apply the environment changes

    reset_all()  # forget cached settings and stores
    from core.bootstrap import ensure_data  # seed data/ (corpus + users)
    from core.config import get_settings  # chunk size / overlap
    from core.ingest import ingest, load_corpus  # indexing
    from core.retrieval import Retriever  # the real retrieval pipeline
    from k1.acl import acl_filter, get_user  # the user's filter
    from k1.evaluate import QA  # the questions

    ensure_data()  # corpus + users present
    s = get_settings()  # settings
    k = k_arg or s.retrieval_top_k  # budget
    docs = load_corpus(s.corpus_dir)  # every document
    # table header: one row per chunking strategy
    print(f"{'strategy':<17} {'chunks':>6} {'avg_words':>10} {'max_words':>10} {'recall@k':>9} {'fact_in_ctx':>12} "
          f"{'index_s':>8}   (k={k}, size={s.chunk_size}, overlap={s.chunk_overlap})")  # header
    for strategy in STRATEGIES:  # one index per strategy
        coll = f"kb_exp_{strategy}"  # its own collection
        t0 = time.perf_counter()  # start timer
        ingest(docs, coll, strategy=strategy, force=True)  # chunk + embed + store
        index_s = time.perf_counter() - t0  # indexing time
        r = Retriever(coll, top_k=k)  # the same pipeline the graph uses
        words = [len(x.text.split()) for x in r.store.iter_records()]  # chunk lengths
        rec, fact = [], []  # per-question results
        for user, q, doc, facts in QA:  # each answerable question
            hits = r.retrieve(q, filter=acl_filter(get_user(user)))  # filtered retrieval
            rec.append(any(h.record.metadata.get("doc_id") == doc for h in hits))  # expected document found?
            ctx = " ".join(h.record.text for h in hits).lower()  # what the model would read
            fact.append(all(f.lower() in ctx for f in facts))  # key fact present?
        # one row: chunk count, average and largest chunk, recall and whether the fact was in the context
        print(f"{strategy:<17} {len(words):>6} {sum(words) / max(len(words), 1):>10.1f} {max(words, default=0):>10} "
              f"{sum(rec) / len(rec):>9.2f} {sum(fact) / len(fact):>12.2f} {index_s:>8.2f}")  # one row


if __name__ == "__main__":  # python -m scripts.chunking_experiment
    main()  # run
