"""k1 - the Permission-Aware Knowledge Assistant (agents, graph, access control, evaluation).

Modules
    acl.py       who may read what: the policy written twice (search filter + Python check) - they must agree
    agents.py    the graph nodes: router, retrieve_source, deny_probe, acl_recheck, injection_scan, graph_context,
                 synthesize, validate, redact, audit
    graph.py     the LangGraph wiring (fan-out per department with Send) and ask_k1() / stream_k1()
    evaluate.py  quality + security suites: QA, ACL leak, injection (with ablation), refusal, PII, latency

Everything platform-level (LLM, embeddings, vector store, chunking, retrieval, guardrails, audit) is in core/.
"""
