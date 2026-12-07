"""e2e/recreate.py - delete the generated folders while the stack runs and check that each one comes back.

Purpose
    The generated folders may be deleted at any time, also while everything runs. This script proves it on the
    running stack (started with start-all.sh / start-all.ps1), one scenario at a time. Each scenario deletes
    something, then waits WITHOUT sending a request until the services' background checks (every
    FOLDER_CHECK_SECONDS, default 5) have put it back:

        vectors     the vector store folder (VECTOR_DIR, e.g. ai/data/vectors-ollama)  -> re-embedded by the agent
        graph       ai/data/graph/ (the knowledge graph)                               -> rebuilt by the agent
        corpus      ai/data/corpus/ (the documents)                                    -> copied from ai/seed/
        backend     backend/data/ (the test users)                                     -> copied from backend/seed/
        logs        the logs folder (LOG_DIR)                                          -> the log runners
        everything  logs, ai/data/ and backend/data/ together                          -> all of the above

    After every scenario the stack must be ready again (GET /ready through the frontend: the agent's index is
    complete, built with the configured embeddings, graph present). At the end it asks questions through the
    frontend - as the CFO and as the intern, so permissions still apply to the rebuilt index - and finds that
    request id in the recreated frontend.log, backend.log and agent.log.

    With VECTOR_BACKEND=mongo the vectors are not a folder: the vectors scenario is skipped here (the agent's
    background check rebuilds a dropped or emptied collection too - tests/test_platform.py proves that).
    On Windows nothing is held open: logs are opened per line, the vector file is replaced atomically, and the local
    profiles keep no checkpoints.sqlite (CHECKPOINTER=memory).

    Deleting ai/data/ throws away the agent's runtime state (the audit chain, the evaluation report, your own corpus
    edits in ai/data/corpus), so the script does nothing unless you pass --yes.
    Uses only the Python standard library (and the helpers of e2e/smoke.py).

Outcome
    One line per check; exit code 0 when all pass, 1 otherwise, 2 without --yes.

Usage
    ./start-all.sh && python e2e/recreate.py --yes
    python e2e/recreate.py --yes --only vectors,logs     (some scenarios)
    python e2e/recreate.py --yes --timeout 600           (Ollama re-embeds the corpus more slowly)

Used by
    CI (.github/workflows/ci.yml job "e2e", after smoke.py), developers.
"""
from __future__ import annotations  # postponed annotations

import argparse  # --yes, --url, --timeout, --only
import shutil  # delete the folders
import sys  # exit code
import time  # waiting
import uuid  # request id
from pathlib import Path  # paths

from smoke import FAILED, call, check, log_dir, setting  # same helpers as the smoke test (e2e/ is on sys.path)

# used here by rel and at module level
ROOT = Path(__file__).resolve().parent.parent  # repository root
AI, BACKEND = ROOT / "ai", ROOT / "backend"  # service folders
# used here by main
SCENARIOS = ("vectors", "graph", "corpus", "backend", "logs", "everything")  # in this order


def under_ai(value: str) -> Path:  # used here by data_dir, vector_dir
    """A path setting of the agent (DATA_DIR, VECTOR_DIR): relative paths are relative to ai/."""
    p = Path(value.replace("\\", "/"))  # Windows separators from .env
    return p if p.is_absolute() else AI / p  # anchored like the agent does


def data_dir() -> Path:  # used here by main, plan, seed_copies
    """The agent's data folder (DATA_DIR, default ai/data)."""
    return under_ai(setting("DATA_DIR", "data"))  # usually ai/data


def vector_dir() -> Path:  # used here by main, plan
    """The folder of the JSON vector store (VECTOR_DIR, default ai/data/vectors)."""
    return under_ai(setting("VECTOR_DIR", "data/vectors"))  # e.g. ai/data/vectors-ollama with the Ollama profile


def json_vectors() -> bool:  # used here by main, plan, run
    """True when the vectors are a file (VECTOR_BACKEND=json), False for MongoDB."""
    return setting("VECTOR_BACKEND", "json").lower() == "json"  # json is the default


def graphrag() -> bool:  # used here by plan
    """True when the knowledge graph is built (GRAPHRAG, default on)."""
    return setting("GRAPHRAG", "true").lower() in ("1", "true", "yes", "on")  # same parsing as the agent


def seed_copies() -> list[Path]:  # used here by plan
    """Every file ai/seed/ puts into the data folder (README.md, users.json, revoked_docs.json, corpus/*.md)."""
    return [data_dir() / p.relative_to(AI / "seed") for p in (AI / "seed").rglob("*") if p.is_file()]  # copies


def logs() -> list[Path]:  # used here by main, plan
    """One log per service."""
    return [log_dir() / f"{s}.log" for s in ("agent", "backend", "frontend")]  # LOG_DIR/<service>.log


def plan(name: str) -> tuple[list[Path], list[Path]]:  # used here by run
    """(folders to delete, files that must come back) for one scenario."""
    vectors = [vector_dir() / "kb.json"] if json_vectors() else []  # the index file
    graph = [data_dir() / "graph" / "kb.json"] if graphrag() else []  # the knowledge graph file
    users = [BACKEND / "data" / "users.json"]  # the backend's test users
    if name == "vectors":  # only the vector store
        return [vector_dir()], vectors  # re-embedded
    if name == "graph":  # only the knowledge graph
        return [data_dir() / "graph"], graph  # rebuilt
    if name == "corpus":  # only the documents
        return [data_dir() / "corpus"], [p for p in seed_copies() if "corpus" in p.parts]  # copied back
    if name == "backend":  # only the backend's folder
        return [BACKEND / "data"], users  # copied back
    if name == "logs":  # only the logs
        return [log_dir()], logs()  # the log runners recreate them
    return [log_dir(), data_dir(), BACKEND / "data"], seed_copies() + vectors + graph + users + logs()  # everything


def rel(p: Path) -> str:  # used here by main, run
    """A path for the output: relative to the repository when it is inside it."""
    try:  # inside the repository
        return str(p.relative_to(ROOT))  # e.g. ai/data/graph
    except ValueError:  # not expected: start-all keeps everything inside the repository
        return str(p)  # absolute


def wait_ready(base: str, timeout: float) -> tuple[bool, str]:  # used here by run
    """Poll GET /ready through the frontend until 200 (index complete) or the timeout."""
    deadline, last = time.time() + timeout, "no answer"  # give up after this
    while time.time() < deadline:  # until ready
        st, body = call(base, "GET", "/ready")  # backend config + the agent's /ready
        if st == 200:  # ready
            return True, ""  # done
        last = f"status {st}: {str(body)[:160]}"  # why not (for the failure line)
        time.sleep(1)  # poll
    return False, last  # still not ready


def run(name: str, base: str, timeout: float) -> None:  # used here by main
    """One scenario: delete, wait for the background checks (no requests), then readiness."""
    if name == "vectors" and not json_vectors():  # MongoDB: no folder to delete
        print(f"  --  vectors: skipped (VECTOR_BACKEND={setting('VECTOR_BACKEND', 'json')}; see the docstring)")  # note
        return  # nothing to do
    folders, want = plan(name)  # what goes, what must come back
    for folder in folders:  # delete
        shutil.rmtree(folder, ignore_errors=True)  # Windows: a file in use would stay; nothing should be in use
    still = [rel(f) for f in folders if f.exists()]  # not deleted
    check(f"{name}: deleted {', '.join(rel(f) for f in folders)}", not still,  # one line: what was deleted ...
          f"still there: {', '.join(still)}" if still else "")  # a detail only when it failed
    t0, deadline = time.time(), time.time() + timeout  # wait for the background checks
    while time.time() < deadline and not all(p.exists() for p in want):  # until every file is back
        time.sleep(0.5)  # poll (no request is sent meanwhile)
    gone = [rel(p) for p in want if not p.exists()]  # still missing
    # one line: how many files came back and how long it took
    check(f"{name}: {len(want)} file(s) back without any request ({time.time() - t0:.1f} s)", not gone,
          ", ".join(gone[:5]))  # all back?
    ok, why = wait_ready(base, timeout)  # the agent finished re-indexing (a request waits for a running repair)
    check(f"{name}: stack ready again", ok, why)  # /ready = 200


# used here by  and at module level
def main() -> int:  # entry point; returns the exit code
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])  # command-line parser
    ap.add_argument("--yes", action="store_true", help="really delete the folders")  # safety
    ap.add_argument("--url", default="http://127.0.0.1:3010", help="frontend base URL")  # where the frontend listens
    ap.add_argument("--timeout", type=int, default=180, help="seconds to wait per scenario (re-embedding)")  # Ollama
    # --only vectors,logs runs some scenarios
    ap.add_argument("--only", default=",".join(SCENARIOS), help=f"comma-separated subset of {', '.join(SCENARIOS)}")
    a = ap.parse_args()  # parse options
    names = [n.strip() for n in a.only.split(",") if n.strip()]  # chosen scenarios
    unknown = [n for n in names if n not in SCENARIOS]  # typos
    if unknown:  # refuse rather than silently skip
        print(f"unknown scenario(s): {', '.join(unknown)} - choose from {', '.join(SCENARIOS)}")  # help
        return 2  # nothing done
    if not a.yes:  # destructive: ask for an explicit flag
        # what --yes would delete ...
        print("This deletes generated folders (the vector store, the knowledge graph, ai/data/corpus, backend/data,\n"
              # ... and that the runtime state goes with it
              "the logs and finally ai/data/ itself - audit chain, evaluation report and corpus edits included) while\n"
              "the stack runs, then checks that they come back. Run again with --yes to do it.")  # what would happen
        return 2  # nothing done
    base = a.url.rstrip("/")  # no trailing slash
    print(f"K1 recreate test against {base}")  # header line
    # where the data, vectors and logs are
    print(f"  data {rel(data_dir())}  vectors {rel(vector_dir()) if json_vectors() else 'MongoDB'}  "
          f"logs {rel(log_dir())}")  # where things are

    st, tok = call(base, "POST", "/auth/dev-token?user=carol")  # the stack answers
    st2, tok2 = call(base, "POST", "/auth/dev-token?user=erin")  # a second scope
    if not check("stack is running (carol and erin sign in)", st == st2 == 200, f"status {st}/{st2}"):  # nothing works
        return 1  # start it first
    carol, erin = tok["access_token"], tok2["access_token"]  # still valid after the delete (signed, not stored)

    for name in names:  # one scenario at a time
        run(name, base, a.timeout)  # delete, wait, ready

    rid = "recreate" + uuid.uuid4().hex[:6]  # the stack still works
    q = {"query": "What is the maximum enterprise value approved for Project Falcon?"}  # restricted question
    st, ans = call(base, "POST", "/k1/ask", carol, q, rid=rid)  # the CFO, through the frontend
    # the CFO's answer still cites the Falcon memo
    check("cited answers work after the deletes", st == 200 and "310 million" in ans.get("answer", ""), f"status {st}")
    st, b = call(base, "POST", "/k1/ask", erin, q)  # the intern: the rebuilt index keeps the ACL metadata
    # the intern is still refused
    check("permissions still apply to the rebuilt index", st == 200 and b.get("refused") is True, f"status {st}")
    time.sleep(1)  # let the last lines reach the files
    found = [p.stem for p in logs()  # services whose recreated log has the id
             # the request id appears in the recreated log
             if p.exists() and rid in p.read_text(encoding="utf-8", errors="replace")]
    check("new lines are written to the recreated logs", len(found) == 3, f"rid={rid} in {found}")  # logging goes on

    print("all checks passed" if not FAILED else f"{len(FAILED)} check(s) failed: {', '.join(FAILED)}")  # summary
    return 0 if not FAILED else 1  # exit code for CI


if __name__ == "__main__":  # python e2e/recreate.py --yes
    sys.exit(main())  # exit with the result
