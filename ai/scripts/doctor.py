"""scripts/doctor.py - check that the configured LLM, embeddings and vector store actually work.

Purpose
    The first thing to run after switching a profile (.\\tasks.ps1 env ollama-json) or editing .env.

        python -m scripts.doctor

Outcome
    Prints the active configuration (no secrets) and one OK/FAIL line per check:
        chat model        one tiny request to the model
        embeddings        vector length equals EMBEDDING_DIM
        vector store      how many chunks, and which embeddings built them vs the current config
        knowledge graph   nodes / edges (GRAPHRAG=true)
        permission check  erin's filter hides fin-004, carol's does not (the ACL filter works on this backend)
        ask               one question through the whole K1 graph returns a cited answer
    Exit code 0 if everything passed, 1 otherwise (usable in scripts and CI).

Used by
    You, and tasks.ps1 / Makefile "doctor".

Uses
    core/config.py, core/llm.py (ask), core/embeddings.py, core/vectorstore, core/graphrag.py, k1/acl.py,
    k1/graph.py.
"""
from __future__ import annotations  # postponed annotations

import time  # per-check duration

from core.config import get_settings  # configuration summary


def check(name: str, fn) -> bool:  # used here by main
    """Run one check, print OK with its detail or FAIL with the error, and return success."""
    t0 = time.perf_counter()  # start timer
    try:  # the check may raise
        detail = fn()  # run it
        print(f"  OK    {name:<28} {detail}  ({(time.perf_counter() - t0) * 1000:.0f} ms)")  # success line
        return True  # passed
    except Exception as exc:  # report every failure, keep going with the next check
        print(f"  FAIL  {name:<28} {type(exc).__name__}: {str(exc)[:200]}")  # failure line with the error
        return False  # failed


# used here by  and at module level
def main() -> int:  # entry point; returns the exit code
    s = get_settings()  # fails here with a clear message if .env is invalid (e.g. missing API key)
    print("Configuration:")  # section header
    for k, v in s.describe().items():  # each summary item
        print(f"  {k:<16} {v}")  # aligned output
    print("Checks:")  # section header
    # imported after printing the configuration, so a broken optional package still shows the config first
    from core.embeddings import fingerprint, get_embeddings
    from core.llm import ask  # one-shot model call
    from core.vectorstore import get_store  # store factory
    from k1.acl import acl_filter, get_user  # users + the ACL filter
    from k1.graph import ask_k1  # the whole graph

    KB = "kb"  # the K1 collection

    # -> "ok: <provider> <dims> dims" when the embedding model answers with the configured vector length
    def embeddings_ok() -> str:
        """The model's vector length must equal EMBEDDING_DIM, or the stores will refuse the vectors."""
        n = len(get_embeddings().embed_query("parental leave"))  # embed a short query
        if n != s.embedding_dim:  # wrong size
            raise ValueError(f"model returns {n} dims but EMBEDDING_DIM={s.embedding_dim}; fix .env")  # explain the fix
        return f"dim={n}"  # detail for the OK line

    ok = check("chat model", lambda: ask("doctor", "Reply with the single word OK.", "ping")[:60])  # round trip to the LLM
    ok &= check("embeddings", embeddings_ok)  # embedding size check
    # how many chunks the vector store holds and which embeddings built it
    ok &= check("vector store", lambda: f"{s.vector_backend}: {get_store(KB).count()} chunks, built with "
                f"{get_store(KB).stored_fingerprint}, config {fingerprint()}")  # mismatch here = run ingest --force
    if s.graphrag:  # the graph is part of the index
        from core.graphrag import KnowledgeGraph  # graph statistics

        ok &= check("knowledge graph", lambda: KnowledgeGraph.load(KB).stats())  # nodes / edges / communities

    def acl_ok() -> str:  # -> "ok" when the permissions work: the intern sees no Falcon passage, the CFO does
        """The filter must hide restricted documents on THIS backend (Mongo filters are built differently)."""
        flt = {"doc_id": "fin-004"}  # the Project Falcon memo (finance leadership + exec only)
        erin = get_store(KB).count({"$and": [acl_filter(get_user("erin")), flt]})  # intern: must be 0
        carol = get_store(KB).count({"$and": [acl_filter(get_user("carol")), flt]})  # CFO: must be > 0
        if erin != 0 or carol == 0:  # the filter does not work
            # the failure message names who saw what
            raise AssertionError(f"erin sees {erin} fin-004 chunks (want 0), carol sees {carol} (want > 0)")
        return f"erin 0 / carol {carol} fin-004 chunks"  # detail

    def ask_ok() -> str:  # -> "ok" when a real question is answered with a citation
        """One question end to end: retrieval, synthesis, citation validation."""
        out = ask_k1("erin", "How many days of annual leave do full-time employees get?")  # easy question
        if out.get("refused") or not out.get("citations"):  # no cited answer
            raise AssertionError(f"no cited answer: {out.get('answer', '')[:120]}")  # show what came back
        return out["answer"][:80]  # start of the answer

    ok &= check("permission filter", acl_ok)  # ACL filter on this backend
    ok &= check("ask (whole graph)", ask_ok)  # end-to-end
    # overall verdict
    print("All good." if ok else "Some checks failed - see above. Common fix: python -m scripts.ingest_knowledge --force")
    return 0 if ok else 1  # 0 = all passed


if __name__ == "__main__":  # python -m scripts.doctor
    raise SystemExit(main())  # exit with the code
