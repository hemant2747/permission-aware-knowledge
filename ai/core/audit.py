"""core/audit.py - append-only, hash-chained audit log (AUDIT_BACKEND=file|mongo).

Purpose
    Record every answer K1 gives: who asked (user id), hashes of the question and the answer, which
    chunks were used and cited, which documents the ACL hid and why, which chunks were flagged for
    prompt injection - IDs and hashes only, never raw text (questions and answers may hold personal data).

    Each entry stores prev_hash and hash = sha256(prev_hash + canonical_json(entry)). Changing or
    deleting any historical entry breaks every hash after it, so verify() can prove the log was not
    edited - a blockchain without the consensus, which is all an auditor needs.

Outcome
    AuditLog("k1").append(type, payload, actor) -> the stored entry (seq, ts, type, actor, payload, hashes)
    AuditLog("k1").verify()                     -> (True, None) or (False, first_bad_seq)
    AuditLog("k1").tail(n)                      -> the last n entries, newest first (admin console)
    file backend:  data/audit/<stream>.jsonl (one JSON entry per line)
    mongo backend: collection audit_<stream> in MONGO_DB, unique index on seq

Production hardening (not in this repo)
    ship entries to WORM storage (Azure immutable blob / S3 Object Lock); periodically anchor the head
    hash somewhere the application cannot write; log IDs and hashes, not raw personal data.

Used by
    k1/agents.py (audit node), agent_api/routes.py (admin: verify, recent entries), scripts/demo.py, tests.

Uses
    core/config.py (AUDIT_BACKEND, DATA_DIR), core/vectorstore (get_mongo_db for the mongo backend).
"""
from __future__ import annotations  # postponed annotations

import hashlib  # sha256
import json  # canonical serialisation
import threading  # lock so concurrent appends in one process cannot fork the chain
from datetime import datetime, timezone  # UTC timestamps
from pathlib import Path  # file backend path
from typing import Any, Iterator  # type hints

from .config import get_settings  # AUDIT_BACKEND, DATA_DIR

# used here by AuditLog._tail, AuditLog.verify
GENESIS = "0" * 64  # the "previous hash" of the very first entry


def canonical(obj: Any) -> str:  # used here by AuditLog.append, AuditLog.verify
    """Deterministic JSON: sorted keys, no spaces. The same entry always gives the same string (and hash)."""
    # sorted keys, compact separators, non-JSON values as strings
    # the same dict always gives the same text (sorted keys, no spaces) - so its hash is stable
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


# used by agent_api/routes.py (_audit_cache_hit); k1/agents.py (audit); used here by AuditLog.append, AuditLog.verify
def sha256(s: str) -> str:  # used for the chain links and to store hashes instead of text
    """Hex SHA-256 of a string."""
    return hashlib.sha256(s.encode("utf-8")).hexdigest()  # 64 hex characters


# used by agent_api/routes.py (_audit_cache_hit, admin_recent, admin_verify); k1/agents.py (audit); scripts/demo.py (main); tested
#   in test_k1.py, test_platform.py
class AuditLog:  # append-only log file DATA_DIR/audit/<stream>.jsonl
    """One named stream of hash-chained entries (K1 uses the stream "k1")."""

    # used by agent_api/routes.py (_audit_cache_hit, admin_recent, admin_verify); k1/agents.py (audit); scripts/demo.py (main);
    #   tested in test_k1.py, test_platform.py
    def __init__(self, stream: str):  # stream = log name, e.g. 'k1'
        self.stream = stream  # stream name: file name or collection suffix
        self.s = get_settings()  # settings at construction time
        self._lock = threading.Lock()  # serialises append() within this process
        if self.s.audit_backend == "mongo":  # MongoDB backend selected
            from .vectorstore import get_mongo_db  # shared MongoDB client (imported lazily)

            self.coll = get_mongo_db()[f"audit_{stream}"]  # e.g. collection "audit_k1"
            self.coll.create_index("seq", unique=True)  # a unique sequence number = no forked chains
            self.path = None  # not used in mongo mode
        else:  # the first entry links to a fixed genesis value
            self.coll = None  # not used in file mode
            self.path = Path(self.s.data_dir) / "audit" / f"{stream}.jsonl"  # e.g. data/audit/k1.jsonl
            self.path.parent.mkdir(parents=True, exist_ok=True)  # create data/audit/ if needed

    def _tail(self) -> tuple[int, str]:  # used here by AuditLog.append
        """(sequence number, hash) of the last entry, or (0, GENESIS) for an empty log."""
        if self.coll is not None:  # mongo: highest seq
            last = self.coll.find_one(sort=[("seq", -1)])  # entry with the highest seq
            return (last["seq"], last["hash"]) if last else (0, GENESIS)  # its seq and hash, or the genesis values
        if not self.path.exists():  # file: no file yet means empty log
            return 0, GENESIS  # empty log
        last_line = ""  # last non-empty line seen
        with open(self.path, "rb") as fh:  # read all lines, keep the last non-empty one
            for line in fh:  # scan the file
                if line.strip():  # ignore blank lines
                    last_line = line.decode()  # keep the latest
        if not last_line:  # file has only blank lines
            return 0, GENESIS  # treat as empty
        d = json.loads(last_line)  # parse the last entry
        return d["seq"], d["hash"]  # where the chain ends

    # used by agent_api/routes.py (_audit_cache_hit); k1/agents.py (audit)
    # -> the stored entry with its own hash (entry_hash) and the previous one (prev_hash)
    def append(self, event_type: str, payload: dict[str, Any], actor: str = "system") -> dict:
        """Add one entry chained to the previous one; returns the stored entry."""
        with self._lock:  # read tail + write must not interleave with another append
            seq, prev = self._tail()  # where the chain currently ends
            entry = {  # the entry before hashing: time, type, actor, payload, link to the previous entry
                "seq": seq + 1,  # next sequence number
                "ts": datetime.now(timezone.utc).isoformat(),  # when (UTC)
                "stream": self.stream,  # which log
                "type": event_type,  # e.g. "k1.answer"
                "actor": actor,  # who asked (the user id from the token)
                "payload": payload,  # event details
                "prev_hash": prev,  # link to the previous entry
            }
            entry["hash"] = sha256(prev + canonical(entry))  # hash covers the previous hash and this entry
            if self.coll is not None:  # MongoDB backend
                self.coll.insert_one(dict(entry))  # copy: insert_one adds an _id field to the dict it gets
            else:  # first entry of a new chain
                self.path.parent.mkdir(parents=True, exist_ok=True)  # data/audit/ may have been deleted while running
                with open(self.path, "a", encoding="utf-8") as fh:  # append-only file
                    fh.write(canonical(entry) + "\n")  # one JSON line per entry
            return entry  # the stored entry (with its hash)

    # used by agent_api/routes.py (admin_verify); scripts/demo.py (main); used here by AuditLog.tail, AuditLog.verify
    def entries(self) -> Iterator[dict]:  # -> every entry in file order (a missing file = no entries)
        """All entries in order."""
        if self.coll is not None:  # MongoDB backend
            for d in self.coll.find({}, {"_id": 0}).sort("seq", 1):  # without Mongo's _id, ordered by seq
                yield d  # one entry at a time
        elif self.path.exists():  # file backend
            with open(self.path, encoding="utf-8") as fh:  # read the JSON-lines file
                for line in fh:  # each entry
                    if line.strip():  # skip blank lines
                        yield json.loads(line)  # parsed entry

    def tail(self, n: int = 20) -> list[dict]:  # used by agent_api/routes.py (admin_recent); tested in test_k1.py
        """The last n entries, newest first (admin console). Reads the whole file: fine for a demo-sized log."""
        if self.coll is not None:  # MongoDB: let the database sort and limit
            return list(self.coll.find({}, {"_id": 0}).sort("seq", -1).limit(n))  # newest first
        last: list[dict] = []  # sliding window of the last n entries
        for e in self.entries():  # oldest to newest
            last.append(e)  # add
            if len(last) > n:  # keep only n
                last.pop(0)  # drop the oldest
        return list(reversed(last))  # newest first

    # used by agent_api/routes.py (admin_verify); scripts/demo.py (main); tested in test_k1.py, test_platform.py
    # -> (True, None) when every link matches, else (False, index of the first broken entry)
    def verify(self) -> tuple[bool, int | None]:
        """Recompute the chain. Returns (ok, first_bad_seq)."""
        prev = GENESIS  # expected previous hash of the first entry
        for e in self.entries():  # walk the chain in order
            body = {k: v for k, v in e.items() if k != "hash"}  # the entry as it was when hashed
            if e["prev_hash"] != prev or sha256(prev + canonical(body)) != e["hash"]:  # link broken or content changed
                return False, e["seq"]  # first broken entry
            prev = e["hash"]  # next entry must point to this hash
        return True, None  # every link checked out
