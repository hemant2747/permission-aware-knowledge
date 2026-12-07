"""app/bootstrap.py - recreate backend/data/ from backend/seed/ whenever it is missing.

Purpose
    backend/data/ is a working folder: you can delete it at any time. It holds the test users for
    AUTH_MODE=dev and a README; both come from the committed seed:

        backend/seed/users.json  -> USERS_FILE            (default backend/data/users.json)
        backend/seed/README.md   -> <folder of USERS_FILE>/README.md

    ensure_data() copies seed files without ever overwriting your edits (add a test user to data/users.json and
    it stays): missing -> copied; unchanged since copied but the seed changed -> updated; edited by you -> kept.
    What was copied is remembered in <folder of USERS_FILE>/.seed-state.json (file -> SHA-256 of the seed version).

    It runs when the backend starts and before test users are read. While the backend runs, missing() (two
    file-exists checks) is called before every request and every FOLDER_CHECK_SECONDS (app/datawatch.py), and
    heal() copies back whatever is gone - so a deleted backend/data/ reappears within seconds, even when nobody
    signs in.

Outcome
    ensure_data() -> list of notes ("restored users.json", ...)
    missing()     -> [] when backend/data/ is complete, else what is gone (["users.json", ".seed-state.json"])
    heal()        -> None when nothing was missing, else the notes of ensure_data()

Used by
    app/main.py (create_app), app/auth.py (before reading USERS_FILE), app/datawatch.py (missing, heal).

Uses
    app/config.py (USERS_FILE).

Tested by
    tests/test_api.py (test_deleted_data_dir_is_recreated, test_deleted_data_dir_comes_back_*).
"""
from __future__ import annotations  # postponed annotations

import hashlib  # file fingerprints
import json  # state file
import logging  # notes in logs/backend.log
import os  # atomic replace
import shutil  # copy seed files
import threading  # one copy at a time
from pathlib import Path  # file-system paths

from .config import ROOT, get_settings  # backend/ folder, USERS_FILE

# used here by ensure_data, heal
log = logging.getLogger("bootstrap")  # logger "bootstrap"
# used here by ensure_data
SEED = ROOT / "seed"  # committed source of backend/data/
# used here by ensure_data
_LOCK = threading.Lock()  # concurrent sign-ins must not copy the same file at once


def _sha(path: Path) -> str:  # used here by ensure_data
    """SHA-256 of a file's bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()  # content fingerprint


def _targets() -> dict[str, Path]:  # used here by ensure_data, missing
    """Seed file name -> where it belongs (next to USERS_FILE)."""
    users = Path(get_settings().users_file)  # where the test users are read from
    return {"users.json": users, "README.md": users.parent / "README.md"}  # seed name -> destination


# used by backend/app/auth.py (_dev_users); backend/app/main.py (create_app); used here by heal; tested in backend/test_api.py
def ensure_data() -> list[str]:
    """Copy seed files that are missing or outdated into the backend's data folder. Returns notes."""
    users = Path(get_settings().users_file)  # where the test users are read from
    targets = _targets()  # seed name -> destination
    notes: list[str] = []  # what changed
    with _LOCK:  # one copy at a time
        users.parent.mkdir(parents=True, exist_ok=True)  # recreate the folder after a delete
        state_file = users.parent / ".seed-state.json"  # what was copied, and which seed version
        try:  # folder may be gone
            state = json.loads(state_file.read_text(encoding="utf-8"))  # previous copies
        except (OSError, ValueError):  # missing (folder deleted) or half-written
            state = {}  # start fresh
        for name, dst in targets.items():  # each seed file
            src = SEED / name  # committed version
            seed_sha = _sha(src)  # its fingerprint
            if not dst.exists():  # deleted (or first run)
                shutil.copyfile(src, dst)  # restore it
                state[name] = seed_sha  # remember the version
                notes.append(f"restored {name}")  # report
            elif _sha(dst) == seed_sha:  # identical to the seed
                state[name] = seed_sha  # in sync
            elif state.get(name) == _sha(dst):  # untouched since copied, seed changed
                shutil.copyfile(src, dst)  # take the new version
                state[name] = seed_sha  # remember it
                notes.append(f"updated {name} from the seed")  # report
            # else: edited by you - keep it
        tmp = state_file.with_suffix(".json.tmp")  # temp file
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")  # full content
        os.replace(tmp, state_file)  # atomic
    for n in notes:  # one line per change in logs/backend.log
        log.info("data: %s", n)  # logs/backend.log
    return notes  # for tests


def missing() -> list[str]:  # used by backend/app/datawatch.py (needs_repair); used here by heal; tested in backend/test_api.py
    """What should be in the backend's data folder but is not; [] when complete (file-exists checks only)."""
    gone = [name for name, dst in _targets().items() if not dst.exists()]  # users.json, README.md
    if not (Path(get_settings().users_file).parent / ".seed-state.json").exists():  # copy record
        gone.append(".seed-state.json")  # restored with the files
    return gone  # [] = complete


def heal() -> list[str] | None:  # used by backend/app/datawatch.py (check)
    """Recreate what missing() reports. None when nothing was missing, else the notes of ensure_data()."""
    gone = missing()  # cheap check
    if not gone:  # the usual case
        return None  # nothing to do
    folder = Path(get_settings().users_file).parent  # backend/data unless USERS_FILE points elsewhere
    try:  # "backend/data" when inside the repository
        where = Path(os.path.relpath(folder, ROOT.parent)).as_posix()  # relative to the repo root
    except ValueError:  # Windows: another drive
        where = str(folder)  # full path
    log.warning("data: missing in %s: %s - recreating from backend/seed/", where, ", ".join(gone))  # logs/backend.log
    return ensure_data()  # copies back what is gone (thread-safe: _LOCK)
