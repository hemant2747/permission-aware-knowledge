"""e2e/recreate.py - delete logs/, ai/data/ and backend/data/ while the stack runs and check that they come back.

Purpose
    The generated folders may be deleted at any time, also while everything runs. This script proves it on the
    running stack (started with start-all.sh / start-all.ps1):
        1. the stack answers (sign-in through the frontend's /api proxy);
        2. deletes logs/, ai/data/ and backend/data/ (on Windows the agent's open checkpoints.sqlite stays - Windows
           does not delete files that are in use - everything else goes);
        3. waits, WITHOUT sending a request, until the background checks have recreated them:
               ai/data/       README.md, users.json, revoked_docs.json and every corpus/*.md from ai/seed/,
                              the vector file and the knowledge graph
               backend/data/  users.json from backend/seed/
               logs/          agent.log, backend.log, frontend.log (the log runner's periodic check)
        4. asks questions through the frontend (as the CFO and as the intern: permissions still apply to the
           rebuilt index), and finds that request id in the recreated logs/frontend.log, logs/backend.log and
           logs/agent.log.
    Deleting ai/data/ throws away the agent's runtime state (the audit chain, the evaluation report, your own
    corpus edits in ai/data/corpus), so the script does nothing unless you pass --yes.
    Uses only the Python standard library (and the helpers of e2e/smoke.py).

Outcome
    One line per check; exit code 0 when all pass, 1 otherwise, 2 without --yes.

Usage
    ./start-all.sh && python e2e/recreate.py --yes
    python e2e/recreate.py --yes --timeout 300          (Ollama re-embeds the corpus more slowly)

Used by
    CI (.github/workflows/ci.yml job "e2e", after smoke.py), developers.
"""
from __future__ import annotations  # postponed annotations

import argparse  # --yes, --url, --timeout
import os  # environment variables win over .env
import shutil  # delete the folders
import sys  # exit code
import time  # waiting
import uuid  # request id
from pathlib import Path  # paths

from smoke import FAILED, call, check  # same HTTP helper and check printer as the smoke test (e2e/ is on sys.path)

ROOT = Path(__file__).resolve().parent.parent  # repository root


def setting(name: str, default: str) -> str:
    """A setting the way the services read it: environment variable first, then the root .env, then the default."""
    if os.environ.get(name):  # the shell wins
        return os.environ[name]  # e.g. VECTOR_DIR exported by start-all for this run
    env = ROOT / ".env"  # shared configuration
    if env.exists():  # created by start-all on the first run
        for line in env.read_text(encoding="utf-8").splitlines():  # KEY=value lines
            if line.startswith(f"{name}="):  # the setting we want
                return line.split("=", 1)[1].strip() or default  # empty -> default
    return default  # not configured


def expected_files() -> list[Path]:
    """Every file that must be back after the delete."""
    ai, backend = ROOT / "ai", ROOT / "backend"  # service folders
    files = [ai / "data" / p.relative_to(ai / "seed") for p in (ai / "seed").rglob("*") if p.is_file()]  # seed copies
    if setting("VECTOR_BACKEND", "json") == "json":  # vectors are a file in ai/data/
        vdir = Path(setting("VECTOR_DIR", "data/vectors"))  # relative to ai/
        files.append((vdir if vdir.is_absolute() else ai / vdir) / "kb.json")  # re-embedded index
    if setting("GRAPHRAG", "true").lower() in ("1", "true", "yes", "on"):  # the graph is part of the index
        files.append(ai / "data" / "graph" / "kb.json")  # rebuilt knowledge graph
    files.append(backend / "data" / "users.json")  # test users
    files += [ROOT / "logs" / f"{s}.log" for s in ("agent", "backend", "frontend")]  # one log per service
    return files  # absolute paths


def main() -> int:  # entry point; returns the exit code
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])  # command-line parser
    ap.add_argument("--yes", action="store_true", help="really delete logs/, ai/data/ and backend/data/")  # safety
    ap.add_argument("--url", default="http://127.0.0.1:3010", help="frontend base URL")  # where the frontend listens
    ap.add_argument("--timeout", type=int, default=120, help="seconds to wait for the folders to come back")  # re-embed
    a = ap.parse_args()  # parse options
    if not a.yes:  # destructive: ask for an explicit flag
        print("This deletes logs/, ai/data/ and backend/data/ (audit chain, evaluation report, corpus edits) while the\n"
              "stack runs, then checks that they come back. Run again with --yes to do it.")  # what would happen
        return 2  # nothing done
    base = a.url.rstrip("/")  # no trailing slash
    print(f"K1 recreate test against {base}")  # header line

    st, tok = call(base, "POST", "/auth/dev-token?user=carol")  # 1. the stack answers
    st2, tok2 = call(base, "POST", "/auth/dev-token?user=erin")  # a second scope
    if not check("stack is running (carol and erin sign in)", st == st2 == 200, f"status {st}/{st2}"):  # nothing works
        return 1  # start it first
    carol, erin = tok["access_token"], tok2["access_token"]  # still valid after the delete (signed, not stored)

    for folder in (ROOT / "logs", ROOT / "ai" / "data", ROOT / "backend" / "data"):  # 2. delete
        shutil.rmtree(folder, ignore_errors=True)  # Windows: files in use stay, the rest goes
    check("logs/, ai/data/ and backend/data/ deleted", not (ROOT / "backend" / "data").exists())  # it happened

    want = expected_files()  # 3. wait for the background checks (no request is sent meanwhile)
    deadline = time.time() + a.timeout  # give up after this
    while time.time() < deadline and not all(p.exists() for p in want):  # until every file is back
        time.sleep(0.5)  # poll
    gone = [str(p.relative_to(ROOT)) for p in want if not p.exists()]  # still missing
    check(f"recreated without any request ({len(want)} files)", not gone, ", ".join(gone[:5]))  # all back?

    rid = "recreate" + uuid.uuid4().hex[:6]  # 4. the stack still works
    q = {"query": "What is the maximum enterprise value approved for Project Falcon?"}  # restricted question
    st, a = call(base, "POST", "/k1/ask", carol, q, rid=rid)  # the CFO, through the frontend
    check("cited answers work after the delete", st == 200 and "310 million" in a.get("answer", ""), f"status {st}")
    st, b = call(base, "POST", "/k1/ask", erin, q)  # the intern: the rebuilt index keeps the ACL metadata
    check("permissions still apply to the rebuilt index", st == 200 and b.get("refused") is True, f"status {st}")
    time.sleep(1)  # let the last lines reach the files
    logs = ROOT / "logs"  # recreated folder
    found = [n for n in ("frontend", "backend", "agent")  # services whose recreated log has the id
             if (logs / f"{n}.log").exists() and rid in (logs / f"{n}.log").read_text(encoding="utf-8", errors="replace")]
    check("new lines are written to the recreated logs", len(found) == 3, f"rid={rid} in {found}")  # logging goes on

    print("all checks passed" if not FAILED else f"{len(FAILED)} check(s) failed: {', '.join(FAILED)}")  # summary
    return 0 if not FAILED else 1  # exit code for CI


if __name__ == "__main__":  # python e2e/recreate.py --yes
    sys.exit(main())  # exit with the result
