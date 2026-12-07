"""app/datawatch.py - keep backend/data/ complete while the backend runs.

Purpose
    backend/data/ (the dev test users, a README) may be deleted at any time - also while the backend runs. Two
    things notice it and copy it back from backend/seed/ (app/bootstrap.py heal()):

        before every request   the middleware in app/main.py calls needs_repair() (two file-exists checks) and,
                               when something is gone, check() before the route runs;
        every few seconds      a background thread calls check() every FOLDER_CHECK_SECONDS (default 5), so the
                               folder comes back even when nobody uses the backend.

Outcome
    needs_repair() -> True when something in backend/data/ is missing (cheap)
    check()        -> None, or the notes of what was restored
    start(seconds) -> background check every `seconds` (0 or less = off); stop() ends it (shutdown)

Used by
    app/main.py (middleware, lifespan).

Uses
    app/bootstrap.py (missing, heal).

Tested by
    tests/test_api.py (test_deleted_data_dir_comes_back_on_any_request, test_background_check_recreates_data).
"""
from __future__ import annotations  # postponed annotations

import logging  # failures, in logs/backend.log
import threading  # background check

from .bootstrap import heal, missing  # what is gone / put it back

# used here by check, start
log = logging.getLogger("datawatch")  # logger "datawatch"
# used here by _loop, start, stop
_STOP = threading.Event()  # set by stop()
# used here by start, stop
_THREAD: threading.Thread | None = None  # the background checker, while it runs


def needs_repair() -> bool:  # used by backend/app/main.py (request_context)
    """True when something in backend/data/ is missing (only file-exists checks)."""
    try:  # a permission problem must not break every request
        return bool(missing())  # [] = complete
    except OSError:  # e.g. the folder is being deleted right now
        return True  # let check() sort it out


def check() -> list[str] | None:  # used by backend/app/main.py (request_context); used here by _loop
    """Repair backend/data/ if needed. Never raises (a failure is logged and retried at the next check)."""
    try:  # copying may fail (disk full, file locked)
        return heal()  # None when nothing was missing
    except Exception:  # keep serving; try again next time
        log.exception("could not recreate backend/data")  # full trace in logs/backend.log
        return None  # nothing restored


def _loop(seconds: float) -> None:  # used here by start
    """Background thread: check() every `seconds` until stop()."""
    while not _STOP.wait(seconds):  # wait returns True (ends the loop) once stop() is called
        check()  # repair if needed


def start(seconds: float) -> None:  # used by backend/app/main.py (lifespan); tested in backend/test_api.py
    """Start the background check (once per process). seconds <= 0 turns it off."""
    global _THREAD  # module-level thread handle
    if seconds <= 0 or (_THREAD is not None and _THREAD.is_alive()):  # off, or already running
        return  # nothing to start
    _STOP.clear()  # a previous stop() may have set it (tests start the app several times)
    _THREAD = threading.Thread(target=_loop, args=(seconds,), name="data-check", daemon=True)  # never blocks exit
    _THREAD.start()  # run
    log.info("checking backend/data every %g s (FOLDER_CHECK_SECONDS)", seconds)  # visible in logs/backend.log


def stop() -> None:  # used by backend/app/main.py (lifespan); tested in backend/test_api.py
    """Stop the background check (shutdown)."""
    global _THREAD  # module-level thread handle
    _STOP.set()  # end the loop
    if _THREAD is not None:  # it was running
        _THREAD.join(timeout=5)  # a copy in progress takes milliseconds
        _THREAD = None  # can be started again
