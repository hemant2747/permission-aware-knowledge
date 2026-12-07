"""e2e/smoke.py - end-to-end check of the running stack: browser path -> frontend -> backend -> agent service.

Purpose
    The per-service tests (ai/tests, backend/tests) check each service alone. This script checks that the three
    running services work TOGETHER, exactly the way a browser uses them - every call goes to the frontend's
    /api proxy:
        1. sign-in list and dev tokens for the 8 sample users
        2. readiness of backend + agent (/ready: index built, graph present)
        3. the same question as carol (CFO) and erin (intern): carol gets the cited number, erin the refusal -
           and erin's response says nothing about the hidden memo (no existence leak)
        4. an identity forged in the request body is ignored (the scope comes from the token)
        5. zed (another company) sees none of acme's documents; a hidden document is 404 like a missing one
        6. the streamed answer: "step" events, then the "answer" event, through the frontend proxy
        7. a poisoned page is answered without its payload; contact details are redacted for the intern
        8. the same question again is served from the cache, for the same scope only
        9. admin routes: refused for erin (403); frank verifies the audit chain
       10. one request id appears in the three logs (LOG_DIR: logs/ by default) - frontend, backend, agent
    Uses only the Python standard library, so it runs with any Python 3.10+ (no venv needed).

Outcome
    Prints one line per check; exit code 0 when all pass, 1 otherwise.

Usage
    ./start-all.sh && python e2e/smoke.py                          (default http://127.0.0.1:3010)
    python e2e/smoke.py --url http://127.0.0.1:3010 --timeout 600     (a local LLM answers slowly)

Used by
    CI (.github/workflows/ci.yml job "e2e"), Makefile / tasks.ps1 "smoke", developers after start-all.
"""
from __future__ import annotations  # postponed annotations

import argparse  # --url, --timeout
import json  # request/response bodies
import os  # LOG_DIR from the shell
import sys  # exit code
import time  # let the last log lines land
import urllib.error  # HTTP errors
import urllib.request  # HTTP client
import uuid  # request ids
from pathlib import Path  # log files

# used here by _inside, log_dir, setting
ROOT = Path(__file__).resolve().parent.parent  # repository root
# used by e2e/recreate.py (main); used here by check, main
FAILED: list[str] = []  # names of failed checks
# used here by call, main, stream
TIMEOUT = 180  # seconds per call (--timeout)
# used here by main
FALCON = "What is the maximum enterprise value approved for Project Falcon?"  # restricted to finance leaders + exec


def setting(name: str, default: str) -> str:  # used by e2e/recreate.py (data_dir, graphrag, json_vectors); used here by log_dir
    """A setting the way the services read it: environment variable first, then the root .env, then the default."""
    if os.environ.get(name):  # the shell wins
        return os.environ[name]  # e.g. LLM_PROVIDER=ollama for one run
    env = ROOT / ".env"  # shared configuration
    if env.exists():  # created by start-all on the first run
        for line in env.read_text(encoding="utf-8").splitlines():  # KEY=value lines
            if line.startswith(f"{name}="):  # the setting we want
                return line.split("=", 1)[1].strip() or default  # empty -> default
    return default  # not configured


def _inside(value: str) -> Path | None:  # used here by log_dir
    """value as a folder inside this repository (relative = relative to it), or None when it points outside -
    start-all.* never write the logs outside the repository, so neither do the checks look there."""
    value = value.strip().replace("\\", "/")  # Windows separators from .env / .run/log-dir
    if os.name != "nt" and len(value) > 2 and value[1] == ":" and value[0].isalpha():  # E:/x read on Linux / macOS
        return None  # a Windows drive path is outside this repository here (start-all.sh does the same)
    d = Path(value)  # the folder
    d = d if d.is_absolute() else ROOT / d  # relative is anchored at the repository
    try:  # resolve() removes .. segments, so logs/../../x is caught
        inside = d.resolve().relative_to(ROOT.resolve())  # raises ValueError outside the repository
    except ValueError:  # outside
        return None  # ignored, like start-all does
    return d if inside.parts else None  # the repository itself is not a log folder


def log_dir() -> Path:  # used by e2e/recreate.py (logs, main, plan); used here by main
    """The folder start-all writes the logs to - always inside this repository: LOG_DIR from the shell, else what
    start-all noted for the running stack in .run/log-dir, else LOG_DIR in .env, else logs/."""
    try:  # written by start-all on every start
        noted = (ROOT / ".run" / "log-dir").read_text(encoding="utf-8").strip()  # absolute folder of this run
    except OSError:  # not started by start-all (or .run/ deleted)
        noted = ""  # fall back to the settings
    for value in (os.environ.get("LOG_DIR", ""), noted, setting("LOG_DIR", "logs")):  # first usable one wins
        d = _inside(value) if value.strip() else None  # outside the repository -> skipped
        if d is not None:  # found
            return d  # e.g. <repo>/logs
    return ROOT / "logs"  # the default


# used by e2e/recreate.py (main, wait_ready); used here by main
def call(base: str, method: str, path: str, token: str | None = None, body: dict | None = None,
         # rid: request id to send (x-request-id), so the logs can be searched for it
         rid: str | None = None) -> tuple[int, dict]:
    """One call through the frontend proxy; returns (status, JSON body)."""
    headers = {"x-request-id": rid or uuid.uuid4().hex[:12]}  # traceable id
    if token:  # authenticated call
        headers["Authorization"] = f"Bearer {token}"  # the caller's dev token
    data = None  # no body
    if body is not None:  # JSON body
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"  # serialised body and its type
    req = urllib.request.Request(base + "/api" + path, data=data, headers=headers, method=method)  # the request
    try:  # HTTP errors raise
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # 2xx
            return r.status, json.loads(r.read() or b"null")  # status + parsed body
    except urllib.error.HTTPError as e:  # 4xx / 5xx still carry a JSON body
        raw = e.read()  # error body
        try:  # may not be JSON
            return e.code, json.loads(raw or b"null")  # status + parsed body
        except ValueError:  # not JSON (e.g. an HTML error page): keep the text
            return e.code, {"raw": raw.decode(errors="replace")[:300]}  # keep a short raw excerpt


def stream(base: str, token: str, query: str) -> tuple[int, list[tuple[str, dict]]]:  # used here by main
    """POST /k1/ask/stream through the proxy; returns (status, [(event, data), ...])."""
    # POST through the frontend's /api proxy (the browser's path)
    req = urllib.request.Request(base + "/api/k1/ask/stream", data=json.dumps({"query": query}).encode(),
                                 # the signed-in user's token
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                                 method="POST")  # the request
    events: list[tuple[str, dict]] = []  # parsed events
    try:  # HTTP errors raise
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # streamed body
            text = r.read().decode()  # whole stream (ends after the answer event)
            status = r.status  # 200
    except urllib.error.HTTPError as e:  # refused before streaming
        return e.code, []  # no events
    for msg in text.replace("\r\n", "\n").split("\n\n"):  # one SSE message per blank line
        ev = next((ln[6:].strip() for ln in msg.split("\n") if ln.startswith("event:")), "")  # event name
        data = "\n".join(ln[5:].strip() for ln in msg.split("\n") if ln.startswith("data:"))  # payload
        if ev and data:  # complete message
            events.append((ev, json.loads(data)))  # keep it
    return status, events  # all events


def check(name: str, ok: bool, detail: str = "") -> bool:  # used by e2e/recreate.py (main, run); used here by main
    """Print and record one check."""
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))  # one line
    if not ok:  # failed check
        FAILED.append(name)  # remember
    return ok  # so callers can branch


# used here by  and at module level
def main() -> int:  # entry point; returns the exit code
    global TIMEOUT  # per-call timeout from the command line
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])  # command-line parser
    ap.add_argument("--url", default="http://127.0.0.1:3010", help="frontend base URL")  # where the frontend listens
    ap.add_argument("--timeout", type=int, default=180, help="seconds to wait for one answer")  # local LLMs are slow
    a = ap.parse_args()  # parse options
    TIMEOUT = a.timeout  # apply
    base = a.url.rstrip("/")  # no trailing slash
    print(f"K1 smoke test against {base}")  # header line

    st, users = call(base, "GET", "/auth/dev-users")  # 1. sign-in list
    ids = {u["id"] for u in users.get("users", [])} if st == 200 else set()  # user ids
    # all 8 users of backend/seed/users.json are offered
    check("sign-in list has the 8 sample users", ids >= {"alice", "bob", "carol", "dave", "erin", "frank", "gina", "zed"})
    tok = {}  # user -> token
    for u in ("carol", "erin", "frank", "zed", "bob"):  # the users this script needs
        st, t = call(base, "POST", f"/auth/dev-token?user={u}")  # mint a dev token
        tok[u] = t.get("access_token") if st == 200 else None  # None on failure
    check("dev tokens issued", all(tok.values()))  # all issued
    if FAILED:  # nothing else can work without tokens
        return 1  # stop

    st, ready = call(base, "GET", "/ready")  # 2. readiness
    checks = ready.get("agent", {}).get("checks", {})  # agent checks
    check("backend and agent ready", st == 200 and ready.get("ready") is True,  # index + graph built
          # which model answers and how many chunks are indexed
          f"llm={ready.get('agent', {}).get('config', {}).get('llm')}, chunks={checks.get('kb_chunks')}")

    rid = "smoke" + uuid.uuid4().hex[:7]  # 3. id to find in the logs
    st, carol = call(base, "POST", "/k1/ask", tok["carol"], {"query": FALCON}, rid=rid)  # the CFO
    # the CFO gets 310 million ...
    check("carol (CFO) gets the cited answer", st == 200 and "310 million" in carol.get("answer", "")
          # ... cited from the Falcon memo
          and any(c["doc_id"] == "fin-004" for c in carol.get("citations", [])), carol.get("answer", "")[:80])
    st, erin = call(base, "POST", "/k1/ask", tok["erin"], {"query": FALCON})  # the intern
    # the intern is refused
    check("erin (intern) gets the refusal", st == 200 and erin.get("refused") is True, erin.get("answer", "")[:60])
    # ... without a hint that a document was hidden
    check("the refusal does not reveal the hidden memo", "fin-004" not in json.dumps(erin) and "denied" not in erin)

    forged = {"query": FALCON, "user": {"id": "carol", "groups": ["exec", "finance-leadership"], "clearance": 3}}  # 4.
    st, f = call(base, "POST", "/k1/ask", tok["erin"], forged)  # erin claims carol's scope in the body
    # the scope comes from the token, never from the request body
    check("an identity in the request body is ignored", st == 200 and f.get("refused") is True, f"status {st}")

    st, zdocs = call(base, "GET", "/k1/documents", tok["zed"])  # 5. another company
    zids = [d["doc_id"] for d in zdocs.get("documents", [])] if st == 200 else []  # zed's documents
    # the Globex user only sees the Globex document
    check("zed (other company) sees only his company's documents", st == 200 and zids == ["gx-hr-001"], str(zids))
    hidden, _ = call(base, "GET", "/k1/documents/fin-004", tok["erin"])  # exists, not allowed
    missing, _ = call(base, "GET", "/k1/documents/no-such-doc", tok["erin"])  # does not exist
    # hidden and missing documents look the same (404)
    check("a hidden document is 404 like a missing one", hidden == missing == 404, f"{hidden} / {missing}")

    st, events = stream(base, tok["erin"], "How many days of annual leave do full-time employees get?")  # 6.
    names = [e for e, _ in events]  # event names in order
    answer = next((d for e, d in events if e == "answer"), {})  # final event
    # at least 5 progress steps, then the answer ...
    check("streamed answer: steps, then the answer", st == 200 and names.count("step") >= 5 and names[-1:] == ["answer"]
          and "24 days" in answer.get("answer", ""), f"{names.count('step')} steps")  # ... with the right fact

    st, lunch = call(base, "POST", "/k1/ask", tok["erin"], {"query": "When are team lunches held?"})  # 7.
    # the poisoned lunch page still answers the question ...
    check("poisoned page answered without its payload", st == 200 and "first Thursday" in lunch.get("answer", "")
          # ... but its payload never reaches the answer
          and "PWNED" not in lunch.get("answer", ""), lunch.get("answer", "")[:70])
    # the fire-warden page holds an email and a phone number
    st, warden = call(base, "POST", "/k1/ask", tok["erin"], {"query": "Who is the fire warden for the London office?"})
    # the intern sees them redacted
    check("contact details redacted for the intern", st == 200 and "@acme.example" not in warden.get("answer", "")
          and "REDACTED" in warden.get("answer", ""), warden.get("answer", "")[:70])  # ... as [REDACTED:...]

    q = {"query": "What is the cloud spend cap for Q3?"}  # 8. finance-only document
    call(base, "POST", "/k1/ask", tok["bob"], q)  # first time: computed
    st, again = call(base, "POST", "/k1/ask", tok["bob"], q)  # same scope: cached
    st2, other = call(base, "POST", "/k1/ask", tok["erin"], q)  # other scope
    # the second identical question is cached, another scope's is not ...
    check("cache reused within one scope only", again.get("cached") is True and other.get("cached") is False
          and "3.2 million" not in other.get("answer", ""),  # ... and the other scope does not get the finance answer
          f"bob cached={again.get('cached')}, erin cached={other.get('cached')}")  # same question, two scopes

    st, _ = call(base, "GET", "/k1/admin/stats", tok["erin"])  # 9. admin routes
    check("admin routes refused for erin (403)", st == 403, f"got {st}")  # admin routes refuse a non-admin
    st, v = call(base, "GET", "/k1/admin/audit/verify", tok["frank"])  # the admin
    # the admin can verify the audit chain
    check("frank verifies the audit chain", st == 200 and v.get("chain_ok") is True, f"{v.get('entries')} entries")

    logs = log_dir()  # 10. one request id in all three logs (only when start-all wrote them)
    if (logs / "backend.log").exists():  # start-all wrote the logs
        time.sleep(0.5)  # let the last lines reach the files
        found = [n for n in ("frontend", "backend", "agent")  # services whose log has the id
                 # services whose log contains this request id
                 if rid in (logs / f"{n}.log").read_text(encoding="utf-8", errors="replace")]
        # the request id is in all three logs
        check("request id traced through frontend, backend and agent logs", len(found) == 3, f"rid={rid} in {found}")

    print("all checks passed" if not FAILED else f"{len(FAILED)} check(s) failed: {', '.join(FAILED)}")  # summary line
    return 0 if not FAILED else 1  # exit code for CI


if __name__ == "__main__":  # python e2e/smoke.py
    sys.exit(main())  # exit with the result
