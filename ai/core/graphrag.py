"""core/graphrag.py - GraphRAG: a knowledge graph built from the chunks, searched without crossing ACLs.

Purpose
    Vector RAG answers "find the passage that says X". It struggles with:
      * multi-hop questions ("which teams approve what the Procurement Team onboards?")
      * overview questions  ("which teams own the main policies?")
    GraphRAG adds a graph of entities and relations extracted from the chunks:

        chunks --extract--> (entity, relation, entity) triples --> graph --Louvain--> communities
        local search : question -> seed entities -> expand one hop -> descriptions, relations, source chunks
        global search: map over communities (partial answer + helpfulness score), reduce the best partials

    ACL rule: every node and edge remembers the chunk ids it came from. At query time only elements backed by at
    least one chunk the user may read are visible, and only descriptions from those chunks are printed - so the
    graph can never become a side channel around document permissions.

Outcome
    build_graph("kb")                          -> KnowledgeGraph saved to data/graph/kb.json (+ MongoDB collections
                                                  kg_kb_nodes / kg_kb_edges when VECTOR_BACKEND=mongo)
    KnowledgeGraph.load("kb").local_search(q, allowed=chunk_ids) -> GraphContext(entities, relations, chunk_ids)
    KnowledgeGraph.load("kb").global_search(q, allowed=chunk_ids) -> combined answer text
    mongo_neighborhood("Finance Team")         -> $graphLookup traversal inside MongoDB (no graph database)

Extraction (GRAPHRAG_EXTRACTOR)
    llm        LLM_MODEL_SMALL extracts typed entities and relations - fewer, cleaner nodes. One call per chunk, so
               every extraction is cached in data/graph/<name>.extractions.json keyed by extractor + model + chunk
               text: a rebuild after editing one document only calls the model for that document's chunks.
    heuristic  capitalised phrases + sentence co-occurrence: crude but instant and deterministic. Also what the
               offline profile (LLM_PROVIDER=fake) uses either way, so the pipeline is testable without a model.

Used by
    core/bootstrap.py (builds the graph after ingest when GRAPHRAG=true), k1/agents.py (graph_context node),
    agent_api/routes.py (admin stats), scripts/doctor.py, tests/test_platform.py.

Uses
    networkx (graph + Louvain communities), core/llm.py (extraction / map / reduce prompts), core/embeddings.py
    (entity linking), core/vectorstore (chunks; MongoDB handle), core/text.py, core/config.py.
"""
from __future__ import annotations  # postponed annotations

import hashlib  # extraction cache keys
import json  # persistence
import logging  # build summary in logs/agent.log
import re  # offline entity extraction
from collections import defaultdict  # chunk votes
from dataclasses import dataclass, field  # GraphContext
from pathlib import Path  # file paths

import networkx as nx  # the graph
from langchain_core.messages import HumanMessage  # heuristic extractor input
from pydantic import BaseModel, Field  # extraction schemas

from .config import get_settings  # paths, backend
from .embeddings import cosine, get_embeddings  # entity linking
from .llm import ask, ask_json, heuristic, last_user_text, model_for  # prompts, small model name
from .text import overlap_score, sentences  # offline helpers
from .vectorstore import get_store  # chunks to extract from

# used here by build_graph
log = logging.getLogger(__name__)  # logger "core.graphrag"


# --------------------------------------------------------------------------- #
# Extraction                                                                    #
# --------------------------------------------------------------------------- #
class Entity(BaseModel):  # used here by Extraction
    """A node: person, team, system, policy, ..."""

    name: str  # canonical name, e.g. "Finance Controller"
    type: str = "CONCEPT"  # PERSON | TEAM | ORG | SYSTEM | POLICY | PROJECT | ROLE | LOCATION | CONCEPT
    description: str = ""  # one sentence grounded in the chunk


class Relation(BaseModel):  # used here by Extraction
    """An edge between two entities."""

    source: str  # entity name
    target: str  # entity name
    relation: str = "related_to"  # owns | manages | uses | approves | depends_on | member_of | governs | ...
    description: str = ""  # one sentence grounded in the chunk


class Extraction(BaseModel):  # used here by KnowledgeGraph.add, build_graph, extract
    """What the extractor returns for one chunk."""

    entities: list[Entity] = Field(default_factory=list)  # nodes
    relations: list[Relation] = Field(default_factory=list)  # edges


# used here by extract
# the extraction prompt (the model must answer with the JSON shape on its last line)
EXTRACT_SYS = """You build a knowledge graph from company documents.
Extract entities of types PERSON, TEAM, ORG, SYSTEM, POLICY, PROJECT, ROLE, LOCATION, CONCEPT and relations between
them (owns, manages, uses, approves, depends_on, member_of, governs, located_in, related_to). Use canonical names
(e.g. "Finance Team" not "the finance folks"). Each description is one sentence grounded ONLY in the text.
Return JSON: {"entities":[{"name","type","description"}], "relations":[{"source","target","relation","description"}]}"""

# capitalised phrases: "Finance Controller", "Vendor Risk Assessment", "Azure Key Vault"
_CAP = re.compile(r"\b([A-Z][A-Za-z0-9&]+(?:[ \-](?:of |for |and )?[A-Z][A-Za-z0-9&]+)*)\b")  # used here by _extract_offline
# used here by _extract_offline
_SKIP = {"The", "This", "All", "Any", "Each", "If", "When", "For", "In", "To", "A", "An", "It", "Our", "We",
         "You", "No", "Yes", "Note", "Please", "Requests", "Employees", "Staff", "Up", "Only", "Do", "Use"}  # not names


def _guess_type(name: str) -> str:  # used here by _extract_offline
    """Entity type from the name's ending (offline extractor only)."""
    low = name.lower()  # case-insensitive
    # entity type from the name's last word (offline extractor only)
    for suffix, t in (("team", "TEAM"), ("policy", "POLICY"), ("project", "PROJECT"), ("committee", "ORG"),
                      # departments and offices, officers and controllers
                      ("department", "ORG"), ("office", "LOCATION"), ("officer", "ROLE"), ("controller", "ROLE")):
        if low.endswith(suffix):  # e.g. "Procurement Team"
            return t  # typed
    if name.isupper() and len(name) <= 8:  # acronyms such as SAST, DLQ
        return "SYSTEM"  # probably a system
    return "CONCEPT"  # default


# used here by extract
@heuristic("graph_extract")
def _extract_offline(messages):  # offline extractor: capitalised phrases become entities, two in one sentence become a relation
    """Offline extractor: capitalised-phrase NER plus "mentioned in the same sentence" relations."""
    text = re.sub(r"^\[[^\]]*\]\s*", "", last_user_text(messages))  # drop the chunk breadcrumb
    ents: dict[str, dict] = {}  # name -> entity
    rels = []  # relations
    for sent in sentences(text):  # each sentence
        names = []  # entities in this sentence
        for m in _CAP.finditer(sent):  # capitalised phrases
            n = m.group(1).strip()  # the phrase
            if n in _SKIP or len(n) < 3 or n.split()[0] in _SKIP:  # sentence starters, short words
                continue  # not an entity
            names.append(n)  # keep
            ents.setdefault(n, {"name": n, "type": _guess_type(n), "description": sent[:200]})  # first mention
        for a, b in zip(names, names[1:]):  # neighbours in the sentence
            if a != b:  # no self loops
                # the sentence is the relation's evidence (kept short)
                rels.append({"source": a, "target": b, "relation": "related_to", "description": sent[:200]})
    return {"entities": list(ents.values())[:25], "relations": rels[:40]}  # bounded


def extract(chunk_text: str) -> Extraction:  # used here by build_graph; tested in test_platform.py
    """Entities and relations of one chunk (GRAPHRAG_EXTRACTOR: small model, or the heuristic)."""
    if get_settings().graphrag_extractor == "heuristic":  # instant, no model call
        return Extraction.model_validate(_extract_offline([HumanMessage(chunk_text)]))  # validated
    return ask_json("graph_extract", EXTRACT_SYS, chunk_text, Extraction, role="small")  # validated


def _extraction_key(text: str) -> str:  # used here by build_graph
    """Cache key: extractor + model + chunk text (another model or an edited chunk = a new extraction)."""
    s = get_settings()  # extractor setting
    heuristic = s.graphrag_extractor == "heuristic" or s.llm_provider == "fake"  # no model involved
    who = "heuristic" if heuristic else f"{s.llm_provider}:{model_for('small')}"  # who produced the extraction
    return hashlib.sha256(f"{who}\0{text}".encode()).hexdigest()[:24]  # short, stable


# --------------------------------------------------------------------------- #
# Graph                                                                         #
# --------------------------------------------------------------------------- #
def _key(name: str) -> str:  # used here by KnowledgeGraph.add, mongo_neighborhood
    """Node key: lower case, single spaces ("Finance  Team" and "finance team" are one node)."""
    return " ".join(name.lower().split())  # normalised


# used here by KnowledgeGraph.local_search
@dataclass
class GraphContext:  # what the graph contributes to one answer: entity and relation lines, with the chunks they came from
    """What local search hands to the synthesizer (as orientation; citations still point at chunks)."""

    entities: list[str] = field(default_factory=list)  # "- Finance Controller (ROLE): ..."
    relations: list[str] = field(default_factory=list)  # "- A <-> B: approves: ..."
    chunk_ids: list[str] = field(default_factory=list)  # chunks that back the context, most relevant first

    def as_text(self) -> str:  # used by k1/agents.py (graph_context); tested in test_platform.py
        """Prompt-ready text."""
        if not self.entities:  # nothing visible
            return ""  # no graph context
        # -> the block of text the synthesizer reads under "GRAPH CONTEXT"
        return "ENTITIES:\n" + "\n".join(self.entities) + "\n\nRELATIONS:\n" + "\n".join(self.relations)


# used by agent_api/routes.py (admin_stats); k1/agents.py (graph_context); scripts/doctor.py (main); used here by build_graph;
#   tested in test_platform.py
class KnowledgeGraph:
    """Entities and relations with per-chunk provenance (desc[chunk_id], rels[chunk_id])."""

    _CACHE: dict[str, tuple[float, "KnowledgeGraph"]] = {}  # path -> (mtime, loaded graph)

    # used by agent_api/routes.py (admin_stats); k1/agents.py (graph_context); scripts/doctor.py (main); used here by build_graph;
    #   tested in test_platform.py
    def __init__(self, name: str = "kb"):
        self.name = name  # graph name (= collection)
        self.g = nx.Graph()  # undirected graph
        self.communities: list[set[str]] = []  # Louvain communities (sets of node keys)
        self._ent_vecs: dict[str, list[float]] = {}  # node key -> embedding (entity linking cache)

    # ------------------------------------------------------------------ build
    def add(self, ex: Extraction, chunk_id: str) -> None:  # used here by build_graph; tested in test_platform.py
        """Merge one chunk's extraction, remembering the chunk on every node and edge it touches."""
        for e in ex.entities:  # nodes
            k = _key(e.name)  # normalised key
            if not k:  # empty name
                continue  # skip
            if k not in self.g:  # new node
                self.g.add_node(k, name=e.name, type=e.type, desc={}, chunks=[])  # provenance containers
            node = self.g.nodes[k]  # the node
            node["desc"][chunk_id] = e.description  # description per chunk (ACL-filterable)
            if chunk_id not in node["chunks"]:  # provenance
                node["chunks"].append(chunk_id)  # this chunk mentions the entity
        for r in ex.relations:  # edges
            a, b = _key(r.source), _key(r.target)  # endpoints
            if a not in self.g or b not in self.g or a == b:  # unknown endpoint or self loop
                continue  # skip
            if not self.g.has_edge(a, b):  # new edge
                self.g.add_edge(a, b, rels={}, weight=0)  # provenance container
            ed = self.g.edges[a, b]  # the edge
            ed["rels"][chunk_id] = f"{r.relation}: {r.description}"  # relation per chunk (ACL-filterable)
            ed["weight"] += 1  # how often the two appear together

    def detect_communities(self, seed: int = 42) -> None:  # used here by build_graph
        """Louvain communities (Microsoft GraphRAG uses hierarchical Leiden - same idea)."""
        if self.g.number_of_nodes() == 0:  # empty graph
            self.communities = []  # none
            return  # done
        # groups of densely connected entities (Louvain; fixed seed = same communities on every run)
        self.communities = [set(c) for c in nx.community.louvain_communities(self.g, weight="weight", seed=seed)]

    # ------------------------------------------------------------------ persistence
    def _path(self) -> Path:  # used here by KnowledgeGraph.load, KnowledgeGraph.save, build_graph
        """data/graph/<name>.json."""
        return Path(get_settings().data_dir) / "graph" / f"{self.name}.json"  # next to the vectors

    def save(self) -> None:  # used here by build_graph
        """Write the JSON file (always) and the MongoDB collections (VECTOR_BACKEND=mongo)."""
        data = {"graph": nx.node_link_data(self.g, edges="links"),  # NetworkX node-link format
                "communities": [sorted(c) for c in self.communities]}  # lists for JSON
        if get_settings().vector_backend == "mongo":  # keep the graph next to the vectors
            from .vectorstore import get_mongo_db  # shared client

            db = get_mongo_db()  # database handle
            db[f"kg_{self.name}_nodes"].delete_many({})  # replace the whole graph
            db[f"kg_{self.name}_edges"].delete_many({})  # replace the whole graph
            comm_of = {n: i for i, c in enumerate(self.communities) for n in c}  # node -> community index
            # MongoDB: one document per entity, with its community and neighbours (for $graphLookup)
            nodes = [{"_id": n, **dict(d), "community": comm_of.get(n), "neighbors": list(self.g.neighbors(n))}
                     for n, d in self.g.nodes(data=True)]  # neighbors array enables $graphLookup
            if nodes:  # insert_many refuses an empty list
                db[f"kg_{self.name}_nodes"].insert_many(nodes)  # nodes
            edges = [{"a": a, "b": b, **d} for a, b, d in self.g.edges(data=True)]  # edges
            if edges:  # insert_many refuses an empty list
                db[f"kg_{self.name}_edges"].insert_many(edges)  # edges
        self._path().parent.mkdir(parents=True, exist_ok=True)  # data/graph/
        tmp = self._path().with_suffix(".json.tmp")  # atomic write
        tmp.write_text(json.dumps(data, default=list), encoding="utf-8")  # sets -> lists
        tmp.replace(self._path())  # swap in

    # used by agent_api/routes.py (admin_stats); k1/agents.py (graph_context); scripts/doctor.py (main)
    @classmethod
    def load(cls, name: str = "kb") -> "KnowledgeGraph":  # -> the graph saved by build_graph (empty when there is none)
        """The saved graph (cached until the file changes); an empty graph when none was built."""
        kg = cls(name)  # empty
        p = kg._path()  # data/graph/<name>.json
        if not p.exists():  # not built (GRAPHRAG=false, or data/ deleted)
            return kg  # empty graph: graph_context returns nothing
        mtime = p.stat().st_mtime  # changes when the graph is rebuilt
        cached = cls._CACHE.get(str(p))  # loaded before?
        if cached and cached[0] == mtime:  # and unchanged
            return cached[1]  # reuse (keeps the entity-vector cache warm too)
        data = json.loads(p.read_text(encoding="utf-8"))  # parse
        kg.g = nx.node_link_graph(data["graph"], edges="links")  # rebuild the graph
        kg.communities = [set(c) for c in data["communities"]]  # rebuild communities
        cls._CACHE[str(p)] = (mtime, kg)  # remember
        return kg  # loaded graph

    # used by agent_api/routes.py (admin_cache_clear, admin_stats); core/bootstrap.py (ingest); scripts/doctor.py (main)
    def stats(self) -> dict:
        """Size summary for the admin console."""
        # -> node, edge and community counts for the Admin page and /ready
        return {"nodes": self.g.number_of_nodes(), "edges": self.g.number_of_edges(),
                "communities": len(self.communities)}  # counts

    # ------------------------------------------------------------------ query helpers
    # used here by KnowledgeGraph.global_search, KnowledgeGraph.link_entities, KnowledgeGraph.local_search
    def _visible(self, node: str, allowed: set[str] | None) -> bool:
        """A node is visible when at least one chunk that mentions it is readable (allowed=None: admin view)."""
        return allowed is None or any(c in allowed for c in self.g.nodes[node]["chunks"])  # provenance check

    # used here by KnowledgeGraph.global_search, KnowledgeGraph.local_search
    def _node_line(self, n: str, allowed: set[str] | None) -> str:
        """One entity line, built ONLY from descriptions of readable chunks."""
        d = self.g.nodes[n]  # node data
        descs = [v for c, v in d["desc"].items() if allowed is None or c in allowed]  # readable descriptions
        return f"- {d['name']} ({d['type']}): {' '.join(dict.fromkeys(descs))[:300]}"  # de-duplicated, bounded

    # used here by KnowledgeGraph.local_search
    def link_entities(self, question: str, allowed: set[str] | None, k: int = 4) -> list[str]:
        """Entity linking: exact mentions in the question first, then embedding similarity."""
        q = question.lower()  # case-insensitive matching
        visible = [n for n in self.g.nodes if self._visible(n, allowed)]  # ACL first
        exact = [n for n in visible if len(n) > 3 and n in q]  # names mentioned verbatim
        if len(exact) >= k or not visible:  # enough exact matches, or nothing visible
            return exact[:k]  # done
        emb = get_embeddings()  # embedding model
        qv = emb.embed_query(question)  # question vector
        missing = [n for n in visible if n not in self._ent_vecs]  # entities not embedded yet
        if missing:  # embed them once (cached on this graph object)
            # "name: description" of every entity that has no embedding yet
            texts = [f"{self.g.nodes[n]['name']}: {' '.join(self.g.nodes[n]['desc'].values())[:300]}" for n in missing]
            for n, v in zip(missing, emb.embed_documents(texts)):  # batched
                self._ent_vecs[n] = v  # remember
        ranked = sorted(visible, key=lambda n: -cosine(qv, self._ent_vecs[n]))  # most similar first
        return list(dict.fromkeys(exact + ranked))[:k]  # exact matches lead

    # used by k1/agents.py (graph_context); tested in test_platform.py
    def local_search(self, question: str, allowed: set[str] | None = None, hops: int = 1, k: int = 4) -> GraphContext:
        """Seed entities -> expand `hops` hops over visible nodes -> lines + backing chunk ids."""
        seeds = self.link_entities(question, allowed, k)  # starting points
        nodes, frontier = set(seeds), set(seeds)  # visited, current ring
        for _ in range(hops):  # breadth-first expansion
            nxt = {m for n in frontier for m in self.g.neighbors(n) if self._visible(m, allowed)}  # visible neighbours
            frontier = nxt - nodes  # new ring
            nodes |= nxt  # visited
        ranked = sorted(nodes, key=lambda n: (n not in seeds, -self.g.degree(n)))[:20]  # seeds first, then hubs
        ctx = GraphContext()  # result
        votes: dict[str, int] = defaultdict(int)  # chunk id -> relevance votes
        for n in ranked:  # each node
            ctx.entities.append(self._node_line(n, allowed))  # readable description only
            for c in self.g.nodes[n]["chunks"]:  # backing chunks
                if allowed is None or c in allowed:  # readable
                    votes[c] += 2 if n in seeds else 1  # seed entities count double
        for a, b, d in self.g.subgraph(ranked).edges(data=True):  # relations among the chosen nodes
            rels = [v for c, v in d["rels"].items() if allowed is None or c in allowed]  # readable relations only
            if rels:  # at least one readable source
                # one line per relation between two found entities, with its first piece of evidence
                ctx.relations.append(f"- {self.g.nodes[a]['name']} <-> {self.g.nodes[b]['name']}: {rels[0][:200]}")
        ctx.chunk_ids = [c for c, _ in sorted(votes.items(), key=lambda x: -x[1])][:8]  # best-backed chunks
        return ctx  # orientation for the synthesizer

    # -> a combined answer from community summaries (map-reduce); a library feature K1's graph does not call
    def global_search(self, question: str, allowed: set[str] | None = None, top: int = 4) -> str:
        """Map-reduce over communities: partial answers with helpfulness scores, then one combined answer."""
        scored = []  # (pre-score, community index, report)
        for i, comm in enumerate(self.communities):  # each community
            vis = [n for n in comm if self._visible(n, allowed)]  # ACL first
            if not vis:  # nothing readable
                continue  # skip
            # the community's entities, most connected first, as the map step's input
            report = "\n".join(self._node_line(n, allowed) for n in sorted(vis, key=lambda n: -self.g.degree(n))[:12])
            scored.append((overlap_score(question, report), i, report))  # cheap pre-ranking
        scored.sort(reverse=True)  # most promising first
        partials = []  # map results
        for _, i, report in scored[:top * 2]:  # only pay model calls for plausible communities
            # map step: a partial answer per community, with a helpfulness score
            out = ask_json("graph_map", MAP_SYS, f"QUESTION: {question}\n\nCOMMUNITY {i}:\n{report}", MapAnswer,
                           role="small")  # partial answer + score
            if out.score > 0:  # helpful
                partials.append(out)  # keep
        partials.sort(key=lambda p: -p.score)  # most helpful first
        if not partials:  # nothing relevant
            return "No relevant information in the knowledge graph."  # honest answer
        joined = "\n\n".join(f"(score {p.score}) {p.answer}" for p in partials[:top])  # reduce input
        return ask("graph_reduce", REDUCE_SYS, f"QUESTION: {question}\n\nPARTIAL ANSWERS:\n{joined}")  # combined


class MapAnswer(BaseModel):  # used here by KnowledgeGraph.global_search
    """Map step answer."""

    answer: str  # partial answer
    score: int = Field(ge=0, le=100)  # helpfulness 0..100


# used here by KnowledgeGraph.global_search
MAP_SYS = """Using ONLY the community description, answer the question partially.
Rate how helpful your partial answer is from 0 (irrelevant) to 100. JSON {"answer","score"}."""  # end of the map prompt
# used here by KnowledgeGraph.global_search
REDUCE_SYS = """Combine the partial answers into one coherent answer. Prefer higher-scored partials, remove duplicates,
and do not add facts that are not in the partials."""  # end of the reduce prompt


@heuristic("graph_map")  # offline answer for the map step (registered for the fake LLM)
def _map_offline(messages):  # -> a partial answer made of the report lines that share words with the question
    """Offline map: the community lines that overlap most with the question."""
    txt = last_user_text(messages)  # prompt
    q = txt.split("\n", 1)[0].replace("QUESTION:", "").strip()  # the question
    lines = [ln for ln in txt.splitlines()[2:] if ln.startswith("- ")]  # entity lines
    best = sorted(lines, key=lambda ln: -overlap_score(q, ln))[:3]  # most relevant lines
    score = int(100 * max((overlap_score(q, ln) for ln in best), default=0))  # helpfulness
    return {"answer": " ".join(ln[2:] for ln in best), "score": score}  # partial answer


@heuristic("graph_reduce")  # offline answer for the reduce step
def _reduce_offline(messages):  # -> the best-scored partial answers joined
    """Offline reduce: the top partial answers joined."""
    txt = last_user_text(messages)  # prompt
    parts = txt.split("PARTIAL ANSWERS:", 1)[-1].strip().split("\n\n")  # partials
    return " ".join(p.split(") ", 1)[-1] for p in parts[:3])  # without the score prefix


# --------------------------------------------------------------------------- #
# used by core/bootstrap.py (ingest)
def build_graph(collection: str = "kb", name: str | None = None, limit: int | None = None) -> KnowledgeGraph:
    """Extract triples from every chunk of a collection, detect communities and persist the graph."""
    kg = KnowledgeGraph(name or collection)  # empty graph
    cache_file = kg._path().with_suffix(".extractions.json")  # data/graph/<name>.extractions.json
    try:  # a missing or broken cache only costs time
        cache = json.loads(cache_file.read_text(encoding="utf-8"))  # key -> extraction
    except (OSError, ValueError):  # first build, or deleted
        cache = {}  # empty
    used: dict[str, dict] = {}  # extractions of the current chunks (the new cache: no stale entries)
    calls = 0  # model calls in this build
    for i, rec in enumerate(get_store(collection).iter_records()):  # every chunk
        if limit and i >= limit:  # optional cap for experiments
            break  # stop
        key = _extraction_key(rec.text)  # extractor + model + text
        try:  # one bad extraction must not kill a 10k-chunk build
            if key in cache:  # extracted before with the same model
                ex = Extraction.model_validate(cache[key])  # reuse
            else:  # new or changed chunk
                ex = extract(rec.text)  # one model call (or the heuristic)
                calls += 1  # count
            used[key] = ex.model_dump()  # keep for the next build
            kg.add(ex, rec.id)  # merge
        except Exception as exc:  # malformed model output, timeout, ...
            log.warning("graph extraction failed for %s: %s", rec.id, exc)  # visible, then continue
    kg.detect_communities()  # Louvain
    kg.save()  # data/graph/<name>.json (+ MongoDB)
    try:  # the cache is an optimisation: never fail the build over it
        cache_file.write_text(json.dumps(used), encoding="utf-8")  # only current chunks
    except OSError as exc:  # e.g. the folder was deleted meanwhile
        log.warning("could not save the extraction cache: %s", exc)  # next build extracts again
    # one summary line per build in logs/agent.log
    log.info("graph %s: %d nodes, %d edges, %d communities (%d new extraction(s), %d cached)", kg.name,
             kg.g.number_of_nodes(), kg.g.number_of_edges(), len(kg.communities), calls, len(used) - calls)  # summary
    return kg  # built graph


# -> entities reachable from `entity` within `depth` hops, computed by MongoDB; a library feature (not used by K1)
def mongo_neighborhood(entity: str, depth: int = 2, name: str = "kb") -> list[dict]:
    """Multi-hop traversal inside MongoDB with $graphLookup (no graph database needed)."""
    from .vectorstore import get_mongo_db  # shared client

    nodes = get_mongo_db()[f"kg_{name}_nodes"]  # node collection
    return list(nodes.aggregate([  # aggregation pipeline
        {"$match": {"_id": _key(entity)}},  # start node
        # MongoDB walks the neighbours lists of the kg_<name>_nodes collection
        {"$graphLookup": {"from": f"kg_{name}_nodes", "startWith": "$neighbors", "connectFromField": "neighbors",
                          # ... up to depth hops; "hops" tells how far each entity is
                          "connectToField": "_id", "as": "reachable", "maxDepth": depth - 1, "depthField": "hops"}},
        {"$project": {"name": 1, "reachable._id": 1, "reachable.type": 1, "reachable.hops": 1}},  # small result
    ]))
