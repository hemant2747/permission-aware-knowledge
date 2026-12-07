"""core/bootstrap.py - recreate ai/data/ from ai/seed/ and keep the K1 index (vectors + graph) up to date.

Purpose
    ai/data/ is a working folder: you can delete it at any time - also while the agent service runs. Everything in
    it is either copied from the committed seed (ai/seed/) or generated from it:

        ai/seed/README.md            -> ai/data/README.md
        ai/seed/users.json           -> ai/data/users.json          (the 8 sample users: tenant, groups, clearance)
        ai/seed/revoked_docs.json    -> ai/data/revoked_docs.json   (urgent removals, checked at query time)
        ai/seed/corpus/*.md          -> ai/data/corpus/*.md         (27 documents with ACL front matter; add yours)
        (generated)                  -> ai/data/vectors*/kb.json    (chunks + vectors; JSON backend)
        (generated)                  -> ai/data/graph/kb.json       (GraphRAG entities/relations, GRAPHRAG=true)
        (generated)                  -> ai/data/audit/, eval/, checkpoints.sqlite

    ensure_data() copies seed files into DATA_DIR without ever overwriting your edits:
        missing in data/                         -> copied
        same as the seed                         -> nothing to do
        unchanged since copied, seed has changed -> updated to the new seed version (a git pull brought a new document)
        edited by you                            -> kept as is
    It remembers what it copied in DATA_DIR/.seed-state.json (relative path -> SHA-256 of the copied seed file).

    needs_ingest() / ingest() rebuild the "kb" collection when it is empty, was built with other embeddings or
    another chunking setup, the corpus changed since the last build, or the graph is missing
    (DATA_DIR/.ingest-state.json keeps a hash of the corpus per vector backend + location + embedding fingerprint +
    chunking settings). Ingestion itself is incremental (core/ingest.py): unchanged documents are skipped.

    While the service runs, missing() and heal() keep the folder complete. missing() is cheap (a few file-exists
    checks), so the agent service calls it before every request and every FOLDER_CHECK_SECONDS
    (agent_api/datawatch.py). When something is gone, heal() puts it back:
        seed files (README, users, corpus/*.md), .seed-state.json -> copied again (ensure_data)
        vectors*/kb.json, graph/kb.json, .ingest-state.json       -> re-indexed (ingest)
        checkpoints.sqlite (CHECKPOINTER=sqlite)                  -> a new, empty database
        audit/                                                 -> recreated; the next entry starts a new chain
    (On Windows the open checkpoints.sqlite cannot be deleted while the service runs; everything else can.)
    A repair that fails (e.g. Ollama down while re-embedding) is retried after RETRY_SECONDS, not on every request.

Outcome
    ensure_data()      -> list of notes ("restored corpus/fin-004.md", ...)
    needs_ingest()     -> None, or the reason the vectors must be rebuilt
    ingest(force)      -> summary dict of a build
    ensure_ready()     -> {"seeded": [...], "ingest": "skipped" | summary}   (both steps; what start-up calls)
    missing()          -> [] when ai/data/ is complete, else what is gone (["corpus/fin-004.md", ...])
    heal(deep)         -> recreates what is gone; deep=True also rebuilds an emptied / dropped vector collection
                          (MongoDB too) and re-indexes documents changed in data/corpus
    heal()             -> None when nothing was missing, else {"missing", "seeded", "ingest", "checkpoints_reset"}
                          (or {"missing", "error", "checkpoints_reset"} when the repair failed)

Used by
    agent_api/main.py (start-up), agent_api/datawatch.py (heal before requests and in the background),
    scripts/ingest_knowledge.py (CLI, run by start-all before the agent starts), scripts/demo.py, k1/evaluate.py,
    tests/conftest.py, ai/Dockerfile (through the ingest CLI).

Uses
    core/config.py (DATA_DIR, VECTOR_BACKEND, VECTOR_DIR, MONGO_DB, CHUNK_*, GRAPHRAG), core/ingest.py,
    core/graphrag.py, core/embeddings.py, core/vectorstore/ (store factory, cached stores), core/retrieval.py (BM25
    cache), core/checkpoint.py (the SQLite file in use).

Tested by
    tests/test_platform.py (test_deleted_data_dir_is_rebuilt_from_seed, test_seed_sync_keeps_edits_and_applies_updates,
    test_heal_*), tests/test_agent_api.py (test_deleted_data_dir_comes_back_while_running).
"""
from __future__ import annotations  # postponed annotations

import hashlib  # file fingerprints
import json  # state files
import logging  # notes in logs/agent.log
import os  # atomic replace
import shutil  # copy seed files
import threading  # one bootstrap at a time
import time  # embedding duration, retry time
from functools import lru_cache  # seed file list
from pathlib import Path  # file-system paths

from .checkpoint import get_checkpointer, reset_checkpointer, sqlite_file  # the SQLite file in use
from .config import ROOT, get_settings  # ai/ folder, DATA_DIR, VECTOR_* settings
from .embeddings import fingerprint  # identifies the embedding model
from .vectorstore import EmbeddingMismatch, cached_stores, get_store, reset_stores  # store factory and cache

# used here by _problems, ensure_data, ensure_ready, heal
log = logging.getLogger(__name__)  # logger "core.bootstrap"
# used here by _seed_files, ensure_data; tested in test_platform.py
SEED = ROOT / "seed"  # committed source of ai/data/
# used by scripts/ingest_knowledge.py; used here by _graph_file, ingest, missing, needs_ingest
KNOWLEDGE = "kb"  # the K1 collection: every chunk of every document, with ACL metadata
# used here by ensure_data
_LOCK = threading.Lock()  # the API start-up and a script must not seed the same folder at once
# used here by heal, repairing
_HEAL_LOCK = threading.Lock()  # one repair at a time (several requests and the background check may notice at once)
# used here by heal
RETRY_SECONDS = 30.0  # after a failed repair, wait this long before trying again (not on every request)
# used here by heal; tested in test_platform.py
_retry_at = 0.0  # time.monotonic() before which heal() does not try again


def _sha(path: Path) -> str:  # used here by ensure_data
    """SHA-256 of a file's bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()  # content fingerprint


def _read_json(path: Path) -> dict:  # used here by ensure_data, ingest, needs_ingest
    """A small JSON state file, or {} when missing or unreadable."""
    try:  # folder may be gone
        return json.loads(path.read_text(encoding="utf-8"))  # parsed state
    except (OSError, ValueError):  # missing (folder deleted) or half-written
        return {}  # start fresh


def _write_json(path: Path, data: dict) -> None:  # used here by ensure_data, ingest
    """Write a state file atomically (temp file + replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)  # the folder may have been deleted
    tmp = path.with_suffix(path.suffix + ".tmp")  # temp file next to it
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")  # full content
    os.replace(tmp, path)  # atomic on Windows and Linux


# used by scripts/chunking_experiment.py (_sweep); scripts/ingest_knowledge.py; used here by ensure_ready; tested in conftest.py,
#   test_platform.py
def ensure_data() -> list[str]:  # -> notes like "restored corpus/fin-004.md" (empty when nothing was missing)
    """Create DATA_DIR (and VECTOR_DIR, audit/) and copy seed files that are missing or outdated. Returns notes."""
    s = get_settings()  # current configuration
    data = Path(s.data_dir)  # ai/data unless DATA_DIR says otherwise
    notes: list[str] = []  # what changed, for the log
    with _LOCK:  # one seeding at a time in this process
        for d in (data, data / "corpus", data / "audit", data / "graph", Path(s.vector_dir)):  # folders K1 uses
            d.mkdir(parents=True, exist_ok=True)  # recreate after a delete
        state_file = data / ".seed-state.json"  # what was copied, and which seed version
        state = _read_json(state_file)  # {} after a delete
        for src in sorted(p for p in SEED.rglob("*") if p.is_file()):  # every seed file
            rel = src.relative_to(SEED).as_posix()  # e.g. "corpus/fin-004.md"
            dst = data / rel  # where it belongs in data/
            seed_sha = _sha(src)  # current seed version
            if not dst.exists():  # deleted (or first run)
                dst.parent.mkdir(parents=True, exist_ok=True)  # sub-folder may be gone too
                shutil.copyfile(src, dst)  # restore it
                state[rel] = seed_sha  # remember the version we copied
                notes.append(f"restored {rel}")  # report
                continue  # next file
            cur = _sha(dst)  # what is in data/ now
            if cur == seed_sha:  # identical to the seed
                state[rel] = seed_sha  # in sync
            elif state.get(rel) == cur:  # untouched since we copied it, but the seed has a new version
                shutil.copyfile(src, dst)  # take the new seed version
                state[rel] = seed_sha  # remember it
                notes.append(f"updated {rel} from the seed")  # report
            # else: you edited it - keep your version
        _write_json(state_file, state)  # save the copy record
    for n in notes:  # one line per change in logs/agent.log
        log.info("data: %s", n)  # logs/agent.log
    return notes  # for scripts and tests


def _knowledge_files() -> list[Path]:  # used here by _knowledge_hash
    """The corpus documents the "kb" collection is built from, in name order."""
    # the documents to index: every markdown file in data/corpus except its README
    return sorted(p for p in Path(get_settings().corpus_dir).rglob("*.md") if p.name.lower() != "readme.md")


def _knowledge_hash() -> str:  # used here by ingest, needs_ingest
    """One hash over the names and contents of all corpus files (changes when any file changes)."""
    h = hashlib.sha256()  # running hash
    for p in _knowledge_files():  # in name order
        h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")  # name and content
    return h.hexdigest()  # combined fingerprint


def _ingest_key() -> str:  # used here by ingest, needs_ingest
    """Which build the state refers to: backend + location + embeddings + chunking + graph setting."""
    s = get_settings()  # current configuration
    where = str(Path(s.vector_dir).resolve()) if s.vector_backend == "json" else f"{s.mongo_uri}/{s.mongo_db}"  # store location
    chunking = f"{s.chunk_strategy}:{s.chunk_size}:{s.chunk_overlap}"  # another chunking setup = another index
    return f"{s.vector_backend}|{where}|{fingerprint()}|{chunking}|graph={s.graphrag}"  # one entry per index variant


def _graph_file() -> Path:  # used by agent_api/main.py (ready); used here by missing, needs_ingest
    """data/graph/kb.json (written by core/graphrag.py)."""
    return Path(get_settings().data_dir) / "graph" / f"{KNOWLEDGE}.json"  # next to the vectors


# used here by needs_ingest
FULL_REBUILD = "index settings changed (or no record of the last build)"  # reason that needs ingest(force=True)


def needs_ingest() -> str | None:  # used here by _problems, ensure_ready; tested in test_platform.py
    """Why the "kb" collection must be (re)built, or None when it is up to date."""
    store = get_store(KNOWLEDGE)  # JSON file or MongoDB collection
    if store.count() == 0:  # never built, or its folder was deleted
        return "collection is empty"  # build it
    stored = getattr(store, "stored_fingerprint", None)  # embeddings that built it
    if stored and stored != fingerprint():  # another embedding model or dimension
        return f"built with '{stored}', config is '{fingerprint()}'"  # rebuild it
    state = _read_json(Path(get_settings().data_dir) / ".ingest-state.json")  # last build per store
    if _ingest_key() not in state:  # never built with these settings (chunking, graph, store) - or state deleted
        return FULL_REBUILD  # every chunk must be rebuilt
    if state[_ingest_key()] != _knowledge_hash():  # files added, edited or removed
        return "corpus changed since the last build"  # incremental: only changed documents
    if get_settings().graphrag and not _graph_file().exists():  # graph deleted (or never built)
        return "knowledge graph missing"  # incremental: documents skipped, graph rebuilt
    return None  # nothing to do


# used by agent_api/routes.py (admin_ingest); scripts/ingest_knowledge.py; used here by ensure_ready; tested in conftest.py
def ingest(force: bool = False) -> dict:  # -> stats of the build: documents indexed / skipped / removed, chunks, graph, seconds
    """Index data/corpus/*.md (incremental unless force) and rebuild the graph. Never mixes embedding spaces."""
    from .graphrag import build_graph  # imported here: graphrag imports the LLM factory (heavier)
    from .ingest import ingest as ingest_docs  # chunk -> embed -> upsert
    from .ingest import load_corpus  # imported here: the ingest code is only needed when something must be indexed

    s = get_settings()  # current configuration
    store = get_store(KNOWLEDGE)  # JSON file or MongoDB collection
    stored = getattr(store, "stored_fingerprint", None)  # which embeddings built the existing data
    if stored and stored != fingerprint() and not force:  # different model: adding would mix vector spaces
        # stop: re-run with --force
        # another embedding model built this store: refuse instead of mixing vectors of different models
        raise EmbeddingMismatch(f"'{KNOWLEDGE}' was built with '{stored}', config is '{fingerprint()}'. Re-run with --force.")
    if force:  # rebuild requested
        store.reset()  # empty the collection; it adopts the current fingerprint
    t0 = time.perf_counter()  # start timer
    stats = ingest_docs(load_corpus(s.corpus_dir), KNOWLEDGE, force=force)  # chunk, embed, upsert
    embed_s = time.perf_counter() - t0  # indexing time
    graph = {}  # graph summary
    if s.graphrag:  # GraphRAG on: entities and relations from every chunk
        t1 = time.perf_counter()  # start timer
        graph = build_graph(KNOWLEDGE).stats() | {"seconds": round(time.perf_counter() - t1, 2)}  # build + save
    state_file = Path(s.data_dir) / ".ingest-state.json"  # last build per store
    state = _read_json(state_file)  # previous builds
    state[_ingest_key()] = _knowledge_hash()  # this build is current for these files
    _write_json(state_file, state)  # save
    # what the caller (start-up, admin page, ingest script) reports
    return {"collection": KNOWLEDGE, "backend": s.vector_backend, **stats, "fingerprint": fingerprint(),
            # how long embedding took, the store's size afterwards and the graph build
            "index_seconds": round(embed_s, 2), "count_in_store": store.count(), "graph": graph,
            "version": store.version}  # summary


# used by agent_api/main.py (lifespan); k1/evaluate.py (evaluate); scripts/demo.py (main); scripts/ingest_knowledge.py; used here
#   by heal; tested in test_agent_api.py, test_platform.py
def ensure_ready() -> dict:  # -> {"seeded": [...], "ingest": "skipped" | stats} - used at start-up and by heal()
    """Seed ai/data/ and bring the index up to date if needed - what every entry point calls first.

    A changed corpus or a missing graph is handled incrementally (only changed documents are re-embedded); an empty
    collection, another embedding model or changed index settings rebuild everything."""
    seeded = ensure_data()  # folders + seed files
    reason = needs_ingest()  # index up to date?
    if reason is None:  # nothing to rebuild
        return {"seeded": seeded, "ingest": "skipped", "fingerprint": fingerprint()}  # quick path
    full = reason not in ("corpus changed since the last build", "knowledge graph missing")  # incremental or not
    log.info("index: %s (%s)", "rebuilding" if full else "updating", reason)  # visible in logs/agent.log
    return {"seeded": seeded, "ingest": ingest(force=full), "reason": reason}  # rebuilt / updated


# --------------------------------------------------------------------------- while the service runs
# used here by _seed_files
@lru_cache(maxsize=8)  # listing the seed folder on every request would cost more than all the other checks together
def _seed_list(seed: str, stamp: tuple) -> tuple[str, ...]:  # -> every file of ai/seed/ (cached until a seed file changes)
    """Seed files below `seed`; `stamp` (folder modification times) changes when files are added or removed."""
    root = Path(seed)  # ai/seed
    return tuple(sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()))  # "knowledge/x.md"


def _seed_files() -> list[str]:  # used here by missing; tested in test_platform.py
    """Relative paths of the seed files that belong in DATA_DIR (README.md, users.json, corpus/*.md, ...)."""
    stamp = tuple(d.stat().st_mtime_ns for d in (SEED, SEED / "corpus") if d.is_dir())  # two stat calls
    return list(_seed_list(str(SEED), stamp))  # cached until the seed folders change


def _stale_stores() -> list[str]:  # used here by heal
    """Cached JSON collections whose file was deleted: their records only exist in this process's memory now."""
    out = []  # collection names
    for name, store in cached_stores().items():  # stores built so far in this process
        path = getattr(store, "path", None)  # JSON stores have a file; MongoDB stores do not
        if path is not None and not Path(path).exists() and store.count() > 0:  # file gone, memory still full
            out.append(name)  # e.g. "kb"
    return out  # [] in the normal case


def _where() -> str:  # used here by heal
    """DATA_DIR for log lines: "ai/data" when it is inside the repository, else the full path."""
    data = Path(get_settings().data_dir)  # configured folder
    try:  # relative to the repository root
        return Path(os.path.relpath(data, ROOT.parent)).as_posix()  # e.g. "ai/data"
    except ValueError:  # Windows: another drive
        return str(data)  # full path


# used by agent_api/datawatch.py (needs_repair); used here by _problems; tested in test_agent_api.py, test_platform.py
def missing() -> list[str]:  # -> [] when DATA_DIR is complete, else what is gone ("corpus/fin-004.md", "graph/kb.json", ...)
    """What should be in DATA_DIR but is not; [] when it is complete. Only file-exists checks - cheap enough to run
    before every request of the agent service."""
    s = get_settings()  # current configuration
    data = Path(s.data_dir)  # ai/data unless DATA_DIR says otherwise
    if not data.is_dir():  # the whole folder was deleted
        return ["the whole folder"]  # nothing else to check
    gone = [rel for rel in _seed_files() if not (data / rel).exists()]  # README.md, users.json, corpus/*.md
    gone += [n for n in (".seed-state.json", ".ingest-state.json", "audit") if not (data / n).exists()]  # bookkeeping
    vectors = Path(s.vector_dir)  # data/vectors (or vectors-<model> with a profile)
    if s.vector_backend == "json" and not (vectors / f"{KNOWLEDGE}.json").exists():  # the index file
        gone.append(f"{vectors.name}/{KNOWLEDGE}.json")  # must be re-indexed
    if s.graphrag and not _graph_file().exists():  # the knowledge graph file
        gone.append(f"graph/{KNOWLEDGE}.json")  # must be rebuilt
    db = sqlite_file()  # checkpoints.sqlite while CHECKPOINTER=sqlite is in use
    if db is not None and not db.exists():  # deleted while the service runs (Linux/macOS)
        gone.append(db.name)  # a new database is needed
    return gone  # [] = complete


def _problems(deep: bool) -> list[str]:  # used here by heal
    """missing(), plus - when deep - why the index itself is not current (needs_ingest): a MongoDB collection that
    was dropped or emptied, vectors built by other embeddings, documents added / edited / removed in data/corpus.
    The deep part reads the store and hashes the corpus, so it runs on the background check only, not per request."""
    gone = missing()  # file-exists checks (cheap)
    if gone or not deep:  # already something to repair, or the quick per-request check
        return gone  # done
    try:  # the store may be unreachable (MongoDB down): then there is nothing we could repair anyway
        reason = needs_ingest()  # None when the index is current
    except Exception as exc:  # unreachable / misconfigured store
        log.debug("data: index check skipped: %s", exc)  # not worth a warning every few seconds
        return []  # try again next time
    return [f"index ({reason})"] if reason else []  # e.g. "index (collection is empty)"


def repairing() -> bool:  # used by agent_api/datawatch.py (needs_repair); tested in test_platform.py
    """True while heal() is recreating something (requests then wait for it: see agent_api/datawatch.py)."""
    return _HEAL_LOCK.locked()  # held for the whole repair


def heal(deep: bool = False) -> dict | None:  # used by agent_api/datawatch.py (check); tested in test_platform.py
    """Recreate whatever is missing (see _problems). None when nothing was missing (or a failed repair waits for its
    retry time). Safe to call from several threads: one repairs, the others find nothing missing afterwards.

    deep=False (before every request): only file-exists checks. deep=True (the background check every
    FOLDER_CHECK_SECONDS): also an emptied / dropped vector collection and documents changed in data/corpus."""
    global _retry_at  # set after a failure
    if _HEAL_LOCK.locked():  # another thread is repairing right now (the vector file is written document by document)
        with _HEAL_LOCK:  # wait until it is done, so the caller never reads a half-built index
            pass  # then look again below
    if time.monotonic() < _retry_at or not _problems(deep):  # waiting after a failure, or nothing to do (usual case)
        return None  # quick path
    with _HEAL_LOCK:  # one repair at a time
        gone = _problems(deep)  # again: another thread may have repaired it while we waited for the lock
        if not gone:  # it did
            return None  # nothing left to do
        shown = ", ".join(gone[:6]) + (f" (+{len(gone) - 6} more)" if len(gone) > 6 else "")  # short list for the log
        log.warning("data: repairing %s - missing or out of date: %s", _where(), shown)  # logs/agent.log
        new_db = False  # whether a new checkpoint database was started
        try:  # re-embedding may fail (Ollama stopped), the disk may be full
            if _stale_stores():  # vector files deleted: drop the in-memory copies
                reset_stores()  # next get_store() reads the (missing) file and starts empty
            from .retrieval import reset_bm25  # BM25 indexes are built from the store's records

            reset_bm25()  # never serve keyword results from a deleted index
            db = sqlite_file()  # SQLite checkpoint file in use
            if db is not None and not db.exists():  # deleted
                reset_checkpointer()  # forget the saver that writes into the deleted file
                new_db = True  # paused responses in it are lost (agent_api/datawatch.py tells the registry)
            ready = ensure_ready()  # seed files + vectors + graph
            if new_db:  # create checkpoints.sqlite now, not on the next response
                get_checkpointer()  # opens data/checkpoints.sqlite and creates its tables
        except Exception as exc:  # keep the service running; try again later
            _retry_at = time.monotonic() + RETRY_SECONDS  # not on every request
            log.exception("data: could not recreate %s completely; next try in %.0f s", _where(), RETRY_SECONDS)  # trace
            return {"missing": gone, "error": f"{type(exc).__name__}: {exc}", "checkpoints_reset": new_db}  # report
        _retry_at = 0.0  # success: no waiting
        log.info("data: %s repaired - %d file(s) from ai/seed/, index %s%s", _where(),  # one summary line in logs/agent.log
                 # "up to date" when the index did not need work
                 len(ready["seeded"]), "up to date" if ready["ingest"] == "skipped" else "updated",
                 ", new checkpoints.sqlite" if new_db else "")  # one summary line in logs/agent.log
        return {"missing": gone, **ready, "checkpoints_reset": new_db}  # what was done
