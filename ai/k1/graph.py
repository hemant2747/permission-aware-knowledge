r"""k1/graph.py - the K1 LangGraph: permission-aware, citation-grounded, injection-resistant RAG.

Purpose
    Wire the nodes of k1/agents.py into one graph:

        START -> router --Send x N--> retrieve_source[hr] ---------\
                       \--Send------> retrieve_source[finance] ----+--> acl_recheck -> injection_scan
                        \--Send-----> deny_probe -----------------/                        |
                                                                        needs_graph? -> graph_context
                                                                                           v
                                         redact <- validate <-(retry once)-> synthesize <--+
                                           v
                                         audit -> END

    The router decides which departments to search; Send starts one retrieve_source per department plus the
    deny_probe, all in parallel. Their results meet in acl_recheck through additive reducers ("retrieved" and
    "denied" lists are concatenated, never overwritten).

Outcome
    ask_k1("carol", "What is the maximum enterprise value approved for Project Falcon?") -> the final state:
        answer "The board approved a maximum enterprise value of 310 million EUR [fin-004#0]."
        citations, refused, audit_hash   (safe to show the user)
        denied, flagged, allowed_chunks  (internal: audit, admin, evaluation - the API never returns them)
    stream_k1(...) yields (node, update) after every node, for the streaming endpoint.

Checkpointing
    The K1 graph never pauses, so CHECKPOINTER=memory compiles it WITHOUT a checkpointer (no per-question state
    piling up in memory). CHECKPOINTER=sqlite|mongo keeps every question's final state (thread "k1-<query_id>")
    for debugging and audit follow-up.

Used by
    agent_api/routes.py (/v1/ask, /v1/ask/stream), k1/evaluate.py, scripts/demo.py, tests/test_k1.py.
"""
from __future__ import annotations  # postponed annotations

import operator  # list concatenation reducer
import threading  # build the compiled graph once
import uuid  # query ids
from typing import Annotated, Any, Iterator, TypedDict  # state typing

from langgraph.graph import END, START, StateGraph  # graph builder
from langgraph.types import Send  # parallel fan-out

from core.checkpoint import get_checkpointer  # memory | sqlite | mongo
from core.config import get_settings  # CHECKPOINTER

from . import agents  # the nodes
from .acl import User, get_user  # identities

# used by agent_api/routes.py (gen)
STEP_LABELS = {  # what the UI shows while a node runs (streaming endpoint)
    # the words the browser shows for each step while a question runs (lib/stream.ts -> StepLedger)
    "router": "Understanding the question",
    "retrieve_source": "Searching documents you can access",  # one per department searched (fan-out)
    "deny_probe": "Recording what the permissions hid",  # what the permissions hid (ids only)
    "acl_recheck": "Re-checking permissions",  # the second permission check on every passage
    "injection_scan": "Scanning for prompt injection",  # passages that try to instruct the model
    "graph_context": "Reading the knowledge graph",  # entities and relations around the question (GRAPHRAG)
    "synthesize": "Writing the answer",  # the answer with citations
    "validate": "Checking every citation",  # every claim must be supported by its passage
    "redact": "Redacting personal data",  # PII redaction for users outside oncall / hr
    "audit": "Writing the audit record",  # hash-chained audit entry
}


def merge_dicts(a: dict | None, b: dict | None) -> dict:  # used here by K1State, stream_k1
    """Reducer for timings: merge the dict updates of several nodes."""
    return {**(a or {}), **(b or {})}  # later keys win


class K1State(TypedDict, total=False):  # used here by _config, after_scan, build_graph, fan_out
    """Everything one question carries through the graph."""

    query_id: str  # 12 hex chars; audit, logs and the response share it
    query: str  # the question
    user: dict  # User.model_dump(): id, tenant, groups, clearance, title
    source: str  # set only inside a Send payload (the department one retriever searches)
    intent: str  # router: policy_lookup | how_to | numbers | people | overview | other
    sources: list[str]  # router: departments to search, or ["all"]
    needs_graph: bool  # router: use GraphRAG context
    retrieved: Annotated[list[dict], operator.add]  # fan-in from the parallel retrievers
    denied: Annotated[list[dict], operator.add]  # deny_probe + acl_recheck (ids and reasons only)
    allowed_chunks: list[dict]  # after the ACL re-check and the injection scan
    flagged: list[dict]  # injection findings
    graph_context: str  # GraphRAG text
    answer: str  # draft, then final
    citations: list[dict]  # {"claim", "chunk_id", "doc_id", "title", "support"}
    unsupported: list[str]  # sentences the validator dropped
    validator_feedback: str  # feedback for the one retry
    attempts: int  # synthesize calls so far
    refused: bool  # True -> answer is the refusal sentence
    refusal_reason: str  # insufficient_evidence | no_supported_claims
    pii_redactions: dict  # {"email": 1, "phone": 1}
    audit_hash: str  # hash of the audit entry (the receipt)
    timings: Annotated[dict, merge_dicts]  # per-node milliseconds
    disable_injection_scan: bool  # evaluation only (ablation)
    disable_citation_validation: bool  # evaluation only (ablation)


def fan_out(state: K1State) -> list[Send]:  # used here by build_graph
    """One retrieve_source per department + one deny_probe, all running in parallel."""
    base = {"query": state["query"], "user": state["user"]}  # what each parallel node needs
    sends = [Send("retrieve_source", {**base, "source": s}) for s in state["sources"]]  # retrievers
    sends.append(Send("deny_probe", base))  # denial recording
    return sends  # LangGraph runs them in one step


def after_scan(state: K1State) -> str:  # used here by build_graph
    """Edge: GraphRAG context only when the router asked for it."""
    return "graph_context" if state.get("needs_graph") else "synthesize"  # next node


def build_graph(checkpointer: Any | None = None):  # used here by get_graph
    """Build and compile the K1 graph."""
    g = StateGraph(K1State)  # state schema
    g.add_node("router", agents.router)  # intent + departments
    g.add_node("retrieve_source", agents.retrieve_source)  # one instance per Send
    g.add_node("deny_probe", agents.deny_probe)  # ids of hidden documents
    g.add_node("acl_recheck", agents.acl_recheck)  # policy check #2
    g.add_node("injection_scan", agents.injection_scan)  # sanitise / quarantine
    g.add_node("graph_context", agents.graph_context)  # GraphRAG (optional)
    g.add_node("synthesize", agents.synthesize)  # cited draft
    g.add_node("validate", agents.validate)  # citation support
    g.add_node("redact", agents.redact)  # PII
    g.add_node("audit", agents.audit)  # hash chain
    g.add_edge(START, "router")  # entry
    g.add_conditional_edges("router", fan_out, ["retrieve_source", "deny_probe"])  # parallel fan-out
    g.add_edge("retrieve_source", "acl_recheck")  # fan-in
    g.add_edge("deny_probe", "acl_recheck")  # fan-in
    g.add_edge("acl_recheck", "injection_scan")  # then scan
    g.add_conditional_edges("injection_scan", after_scan, ["graph_context", "synthesize"])  # graph or not
    g.add_edge("graph_context", "synthesize")  # graph context feeds the synthesizer
    g.add_edge("synthesize", "validate")  # always validate
    g.add_conditional_edges("validate", agents.after_validate, ["synthesize", "redact"])  # one retry
    g.add_edge("redact", "audit")  # then audit
    g.add_edge("audit", END)  # done
    return g.compile(checkpointer=checkpointer)  # runnable graph


# used here by get_graph
_GRAPHS: dict[Any, Any] = {}  # checkpointer identity -> compiled graph
# used here by get_graph
_LOCK = threading.Lock()  # the agent service handles questions in parallel threads


# used by agent_api/datawatch.py (check); agent_api/main.py (lifespan); agent_api/routes.py (ask); used here by ask_k1, stream_k1
def get_graph():
    """The compiled graph for the current CHECKPOINTER (rebuilt when the checkpointer object changes, e.g. after
    data/checkpoints.sqlite was deleted and recreated)."""
    saver = None if get_settings().checkpointer == "memory" else get_checkpointer()  # see module docstring
    key = id(saver) if saver is not None else "none"  # one graph per saver object
    with _LOCK:  # build once
        if key not in _GRAPHS:  # first use (or a new saver)
            _GRAPHS.clear()  # the old saver's graph is no longer needed
            _GRAPHS[key] = build_graph(saver)  # compile
        return _GRAPHS[key]  # cached


# used by agent_api/routes.py (ask, gen); used here by ask_k1, stream_k1
def initial_state(user: User | dict, query: str, query_id: str | None = None, **flags: Any) -> K1State:
    """The input state for one question."""
    u = user.model_dump() if isinstance(user, User) else dict(user)  # plain dict in the state
    # the state the graph starts from: new id, the question, the signed-in user's scope, no retries yet
    return {"query_id": query_id or uuid.uuid4().hex[:12], "query": query, "user": u, "attempts": 0,
            **flags}  # flags: disable_injection_scan / disable_citation_validation (evaluation only)


def _config(state: K1State) -> dict:  # used here by ask_k1, stream_k1
    """LangGraph run config: one thread per question."""
    return {"configurable": {"thread_id": f"k1-{state['query_id']}"}}  # thread id = query id


# used by k1/evaluate.py (_run); scripts/demo.py (show); scripts/doctor.py (ask_ok); tested in test_k1.py
def ask_k1(user: str | User | dict, query: str, **flags: Any) -> dict:
    """Run one question and return the final state. `user` is a user id from users.json, a User or a dict."""
    u = get_user(user) if isinstance(user, str) else user  # resolve ids through users.json
    state = initial_state(u, query, flags.pop("query_id", None), **flags)  # input
    return get_graph().invoke(state, _config(state))  # run to the end


# used by agent_api/routes.py (gen)
def stream_k1(user: User | dict, query: str, query_id: str | None = None) -> Iterator[tuple[str, dict, dict]]:
    """Run one question and yield (node, update, state_so_far) after every node."""
    state = initial_state(user, query, query_id)  # input
    final: dict = dict(state)  # accumulated state (lists are concatenated like the reducers do)
    for update in get_graph().stream(state, _config(state), stream_mode="updates"):  # one dict per finished node
        for node, delta in update.items():  # node name -> its partial update
            for k, v in (delta or {}).items():  # merge like the graph's reducers
                if k in ("retrieved", "denied"):  # additive lists
                    final[k] = final.get(k, []) + list(v)  # concatenate
                elif k == "timings":  # merged dict
                    final[k] = merge_dicts(final.get(k), v)  # merge
                else:  # plain overwrite
                    final[k] = v  # replace
            yield node, delta or {}, final  # the caller turns this into SSE events
