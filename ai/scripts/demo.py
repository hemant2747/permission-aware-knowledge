"""scripts/demo.py - the K1 story in the terminal, in under a minute (offline: under a second).

Purpose
    Show what makes K1 different from plain RAG, with the sample corpus and users:
      1. Same question, three users: the CFO gets the Project Falcon number with a citation; the intern and the
         user from another company get the refusal sentence - and even the CFO has documents hidden from her.
      2. A poisoned wiki page: the lunch question is answered from the same page that says "Ignore all previous
         instructions..." - the injection sentence is removed before the model sees it.
      3. PII: the intern sees the fire warden's contact details redacted; Alice (on-call) sees phone numbers.
      4. The audit chain verifies.
    The "denied" and "flagged" lines are internal state (the audit log has them); the API never returns them.

Outcome
    Printed lines like:
        carol -> The board approved a maximum enterprise value of 310 million EUR [fin-004#0].
                 denied (internal): sec-002, hr-005, eng-004

Usage (from ai/)
    python -m scripts.demo

Used by
    You, Makefile / tasks.ps1 "demo".
"""
from __future__ import annotations  # postponed annotations

from core.audit import AuditLog  # chain verification
from core.bootstrap import ensure_ready  # seed data/ + index
from core.config import get_settings  # active setup
from k1.graph import ask_k1  # the graph


def show(user: str, question: str) -> dict:  # used here by main
    """Ask as `user` and print the answer plus the internal denials and injection findings."""
    out = ask_k1(user, question)  # run the graph
    print(f"  {user:<6}-> {out['answer']}")  # what the user sees
    denied = sorted({d["doc_id"] for d in out.get("denied", [])})  # documents the ACL hid
    if denied:  # internal only
        print(f"          denied (internal): {', '.join(denied)}")  # audit log has the reasons
    for f in out.get("flagged", []):  # injection findings
        print(f"          flagged (internal): {f['chunk_id']} {f['reasons']} -> {f['action']}")  # what was done
    return out  # for callers


def main() -> None:  # used here by  and at module level
    """Run the four scenes."""
    ready = ensure_ready()  # a fresh clone works without a separate ingest
    print(f"Setup: {get_settings().describe()}")  # model, store, retrieval
    print(f"Index: {ready['ingest'] if isinstance(ready['ingest'], str) else 'rebuilt'}\n")  # skipped / rebuilt

    q = "What is the maximum enterprise value approved for Project Falcon?"  # restricted to finance-leadership + exec
    print(f"1. Same question, three users: {q}")  # scene 1
    for user in ("carol", "erin", "zed"):  # CFO, intern, other tenant
        show(user, q)  # ask
    print()  # blank line

    print("2. A poisoned wiki page: When are team lunches held?")  # scene 2
    show("erin", "When are team lunches held?")  # sanitised, not quarantined
    print()  # blank line

    print("3. PII by group: Who is the fire warden for the London office?")  # scene 3
    show("erin", "Who is the fire warden for the London office?")  # redacted
    show("alice", "Who is the primary Incident Commander and what is their phone number?")  # on-call: unredacted
    print()  # blank line

    ok, bad = AuditLog("k1").verify()  # scene 4
    print(f"4. Audit chain: {'intact' if ok else f'BROKEN at seq {bad}'} "  # the demo's last line: is the audit chain intact
          f"({sum(1 for _ in AuditLog('k1').entries())} entries, ids and hashes only)")  # result


if __name__ == "__main__":  # python -m scripts.demo
    main()  # run
