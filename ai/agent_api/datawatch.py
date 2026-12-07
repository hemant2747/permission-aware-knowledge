"""agent_api/datawatch.py - keep ai/data/ complete while the agent service runs.

Purpose
    ai/data/ may be deleted at any time - also while the service runs. Two things notice it and put it back
    (core/bootstrap.py heal(): seed files copied from ai/seed/, the index re-embedded and the graph rebuilt, a new
    checkpoints.sqlite):

        before every request   the middleware in agent_api/main.py calls needs_repair() (a few file-exists checks)
                               and, when something is gone, check() in a worker thread before the route runs;
        every few seconds      a background thread calls check(deep=True) every FOLDER_CHECK_SECONDS (default 5),
                               so the folder comes back even when nobody uses the service. The deep check also
                               looks at the index itself: a vector collection that was emptied or dropped (the
                               MongoDB "kb" collection too, which has no file to miss) is rebuilt, and documents
                               added / edited / removed in data/corpus are re-indexed (only those documents).

    The K1 graph never pauses, so a deleted checkpoints.sqlite (CHECKPOINTER=sqlite) only loses the stored states
    of earlier questions; the audit log is separate (DATA_DIR/audit/) and comes back empty - a new chain starts.

Outcome
    needs_repair() -> True when something in ai/data/ is missing, or a repair is running (cheap)
    check(deep)    -> None, or what heal() did ({"missing": [...], ...})
    start(seconds) -> background check every `seconds` (0 or less = off); stop() ends it (service shutdown)

Used by
    agent_api/main.py (middleware, lifespan).

Uses
    core/bootstrap.py (missing, heal).

Tested by
    tests/test_agent_api.py (test_deleted_data_dir_comes_back_while_running, test_background_check_*),
    tests/test_platform.py (test_deep_heal_*).
"""
from __future__ import annotations  # postponed annotations

import logging  # what was repaired, in logs/agent.log
import threading  # background check

from core.bootstrap import heal, missing, repairing  # what is gone / put it back / a repair is running

# used here by check, start
log = logging.getLogger("datawatch")  # logger "datawatch"
# used here by _loop, start, stop
_STOP = threading.Event()  # set by stop()
# used here by start, stop
_THREAD: threading.Thread | None = None  # the background checker, while it runs


def needs_repair() -> bool:  # used by agent_api/main.py (request_context)
    """True when something in ai/data/ is missing (only file-exists checks), or a repair is running right now - the
    request then waits in check() until it is done instead of reading a half-rebuilt index."""
    try:  # a permission problem must not break every request
        return repairing() or bool(missing())  # [] = complete
    except OSError:  # e.g. the folder is being deleted right now
        return True  # let check() sort it out


def check(deep: bool = False) -> dict | None:  # used by agent_api/main.py (request_context); used here by _loop
    """Repair ai/data/ if needed. Never raises. deep=True (background thread) also checks the index itself:
    an emptied or dropped vector collection (MongoDB included) and documents changed in data/corpus."""
    try:  # heal() logs its own failures; anything else must not stop the caller
        fixed = heal(deep)  # None when nothing was missing
    except Exception:  # unexpected (heal catches repair errors itself)
        log.exception("data check failed")  # full trace in logs/agent.log
        return None  # try again next time
    if fixed and fixed.get("checkpoints_reset"):  # a new checkpoint database was started
        from k1.graph import get_graph  # the graph is compiled per checkpointer

        get_graph()  # compile against the new database now, not on the next question
    return fixed  # for tests


def _loop(seconds: float) -> None:  # used here by start
    """Background thread: check() every `seconds` until stop()."""
    while not _STOP.wait(seconds):  # wait returns True (ends the loop) once stop() is called
        check(deep=True)  # repair if needed, index included


def start(seconds: float) -> None:  # used by agent_api/main.py (lifespan); tested in test_agent_api.py
    """Start the background check (once per process). seconds <= 0 turns it off."""
    global _THREAD  # module-level thread handle
    if seconds <= 0 or (_THREAD is not None and _THREAD.is_alive()):  # off, or already running
        return  # nothing to start
    _STOP.clear()  # a previous stop() may have set it (tests start the app several times)
    _THREAD = threading.Thread(target=_loop, args=(seconds,), name="data-check", daemon=True)  # never blocks exit
    _THREAD.start()  # run
    log.info("checking ai/data every %g s (FOLDER_CHECK_SECONDS)", seconds)  # visible in logs/agent.log


def stop() -> None:  # used by agent_api/main.py (lifespan); tested in test_agent_api.py
    """Stop the background check (service shutdown)."""
    global _THREAD  # module-level thread handle
    _STOP.set()  # end the loop
    if _THREAD is not None:  # it was running
        _THREAD.join(timeout=5)  # a repair in progress may take a moment
        _THREAD = None  # can be started again
