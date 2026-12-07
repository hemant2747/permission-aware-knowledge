"""core/checkpoint.py - LangGraph checkpointer factory: CHECKPOINTER=memory|sqlite|mongo.

Purpose
    A checkpointer saves the state of a LangGraph thread after every step: one thread per question
    (thread_id "k1-<query_id>"), so a question's full state - retrieved chunks, denials, flags, the draft
    answer and its validation - can be inspected afterwards, and a long run survives a crash.

        memory -> langgraph.checkpoint.memory.InMemorySaver   (lost when the process stops; tests)
        sqlite -> data/checkpoints.sqlite                      (survives restarts; pip install -e ".[sqlite]")
        mongo  -> MONGO_URI / MONGO_DB                          (survives restarts, shared by replicas; [mongo])

Outcome
    get_checkpointer() -> one saver object for this process; reset_checkpointer() forgets it.
    sqlite_file()      -> path of the SQLite file the saver in use writes to (None for memory / mongo / not built yet);
                          core/bootstrap.py checks it still exists, and starts a new file if ai/data/ was deleted.
    If the package for sqlite/mongo is missing, a warning is logged and the in-memory saver is used.

Used by
    k1/graph.py (get_graph() compiles the K1 graph with it), core/__init__.py (reset),
    core/bootstrap.py (heal: a deleted checkpoints.sqlite), tests/test_platform.py.

Uses
    core/config.py; langgraph; optional langgraph-checkpoint-sqlite, langgraph-checkpoint-mongodb, pymongo.
"""
from __future__ import annotations  # postponed annotations

import logging  # warn when an optional package is missing
import threading  # one saver per process, even when several threads ask at once
from pathlib import Path  # the SQLite file

from .config import get_settings  # CHECKPOINTER, DATA_DIR, MONGO_URI, MONGO_DB

# used here by _build
log = logging.getLogger(__name__)  # logger "core.checkpoint"
# used here by get_checkpointer, reset_checkpointer, sqlite_file
_SAVER = None  # the cached saver for this process
# used here by _build, reset_checkpointer, sqlite_file
_SQLITE_FILE: Path | None = None  # data/checkpoints.sqlite while the cached saver is the SQLite one
# used here by get_checkpointer, reset_checkpointer
_LOCK = threading.Lock()  # the agent service's response threads may all ask for the saver at the same moment


def get_checkpointer():  # used by core/bootstrap.py (heal); k1/graph.py (get_graph); tested in test_platform.py
    """Return the configured checkpointer (built once per process, thread-safe)."""
    global _SAVER  # we assign the module-level cache below
    if _SAVER is not None:  # already built: reuse it (one connection per process)
        return _SAVER  # reuse
    with _LOCK:  # without it, parallel first calls each opened their own SQLite connection and ran the table
        #          setup at the same time -> "database is locked" on Windows
        if _SAVER is None:  # another thread may have built it while we waited
            _SAVER = _build()  # build once
    return _SAVER  # the saver in use


def _build():  # used here by get_checkpointer
    """Create the saver for CHECKPOINTER (called once, under _LOCK)."""
    global _SQLITE_FILE  # remembered for sqlite_file()
    s = get_settings()  # read CHECKPOINTER and connection settings
    from langgraph.checkpoint.memory import InMemorySaver  # always available with langgraph

    saver = InMemorySaver()  # default and fallback
    try:  # optional packages may be missing
        if s.checkpointer == "sqlite":  # SQLite file
            import sqlite3  # standard library database driver

            from langgraph.checkpoint.sqlite import SqliteSaver  # [sqlite] extra

            s.data_dir.mkdir(parents=True, exist_ok=True)  # make sure data/ exists
            # check_same_thread=False: the API and the response pool use the graph from different threads;
            # timeout=30: wait for a lock held by another process (a second agent, antivirus) instead of failing at once
            # one file for every stored graph state; usable from several threads; wait up to 30 s for a lock
            conn = sqlite3.connect(s.data_dir / "checkpoints.sqlite", check_same_thread=False, timeout=30)
            saver = SqliteSaver(conn)  # stores checkpoints in data/checkpoints.sqlite
            saver.setup()  # create tables / WAL mode now, in one thread, instead of on the first parallel request
            _SQLITE_FILE = s.data_dir / "checkpoints.sqlite"  # the file to watch (core/bootstrap.py)
        elif s.checkpointer == "mongo":  # MongoDB
            from langgraph.checkpoint.mongodb import MongoDBSaver  # [mongo] extra
            from pymongo import MongoClient  # MongoDB driver

            saver = MongoDBSaver(MongoClient(s.mongo_uri), db_name=s.mongo_db)  # checkpoints collections in MONGO_DB
    except ImportError as exc:  # optional package not installed
        log.warning("checkpointer %s unavailable (%s); using in-memory", s.checkpointer, exc)  # fall back, keep running
    return saver  # cached by get_checkpointer()


def sqlite_file() -> Path | None:  # used by core/bootstrap.py (heal, missing); tested in test_platform.py
    """The SQLite file the saver in use writes to, or None (in-memory / MongoDB saver, or none built yet)."""
    return _SQLITE_FILE if _SAVER is not None else None  # only meaningful while a SQLite saver is cached


def reset_checkpointer() -> None:  # used by core/bootstrap.py (heal)
    """Forget the cached saver (core.reset_all(); the restart test; core/bootstrap.py after checkpoints.sqlite was
    deleted). A response still running keeps the old saver until it finishes; the next one gets a new saver."""
    global _SAVER, _SQLITE_FILE  # assign the module variables
    with _LOCK:  # not while another thread is building it
        _SAVER, _SQLITE_FILE = None, None  # rebuilt on next use
