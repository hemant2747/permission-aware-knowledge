"""tests/test_agent_api.py - the agent service's HTTP API (agent_api/), called the way the backend calls it.

What each test proves
    test_probes_need_no_token                     /health and /ready answer without the service token
    test_v1_routes_require_the_service_token      missing or wrong X-Service-Token -> 401 on /v1 and /metrics
    test_same_question_different_users            the CFO gets the number, the intern the refusal - and the refusal
                                                  says nothing about fin-004 (no existence leak)
    test_response_is_an_allow_list                no denied / flagged / allowed_chunks fields in any response
    test_cache_is_scoped_per_permission_set       a cached answer is reused for the same scope only; cache hits are
                                                  audited; refusals are never cached
    test_stream_emits_steps_then_the_answer       SSE: "step" events with labels, then one "answer" event
    test_documents_list_follows_the_acl           the documents list is the user's view; a hidden document's page is
                                                  404, exactly like a document that does not exist
    test_request_body_is_validated                too short / missing identity -> 422
    test_admin_routes                             stats, audit verify / recent, cache clear, ingest, evaluation
    test_deleted_data_dir_comes_back_while_running  ai/data deleted under a running service: the next request
                                                  recreates it (files, vectors, graph) before the route runs
    test_background_check_recreates_without_requests  the FOLDER_CHECK_SECONDS thread does it with no request at all

Covers
    agent_api/main.py, agent_api/routes.py, agent_api/security.py, agent_api/datawatch.py
    (through FastAPI's TestClient - no server needed).

Used by
    pytest (cd ai && pytest -q), make test-ai / .\tasks.ps1 test, CI job "ai".

Outcome
    one pass/fail per test; any failure fails the CI job.
"""
import shutil  # delete a data dir like the user would
import time  # polling deadline

from fastapi.testclient import TestClient  # calls the app in-process

from agent_api import datawatch, routes  # data check, routes (cache)
from agent_api.main import app  # the agent service
from k1.acl import get_user  # sample identities

# used here by ask, test_admin_routes, test_deleted_data_dir_comes_back_while_running, test_documents_list_follows_the_acl
client = TestClient(app)  # one in-process client for all tests
# used here by ask, test_admin_routes, test_deleted_data_dir_comes_back_while_running, test_documents_list_follows_the_acl
H = {"X-Service-Token": "test-service-token"}  # the token tests/conftest.py configures
# used here by test_response_is_an_allow_list, test_same_question_different_users
FALCON = "What is the maximum enterprise value approved for Project Falcon?"  # restricted question


# used here by ask, test_deleted_data_dir_comes_back_while_running, test_documents_list_follows_the_acl,
#   test_request_body_is_validated
def who(user_id: str) -> dict:
    """The identity the backend would send for a user."""
    return get_user(user_id).model_dump()  # id, tenant, groups, clearance, title


# used here by test_admin_routes, test_cache_is_scoped_per_permission_set, test_response_is_an_allow_list,
#   test_same_question_different_users
def ask(user_id: str, query: str) -> dict:
    """POST /v1/ask as a user."""
    r = client.post("/v1/ask", json={"query": query, "user": who(user_id)}, headers=H)  # call
    assert r.status_code == 200, r.text  # success
    return r.json()  # body


# collected and run by pytest
def test_probes_need_no_token():  # liveness and readiness are open (start scripts and orchestrators poll them)
    assert client.get("/health").json() == {"status": "ok", "service": "agent"}  # process is up
    r = client.get("/ready")  # readiness
    assert r.status_code == 200 and r.json()["checks"]["kb_chunks"] > 0 and r.json()["checks"]["graph_ok"]  # index
    assert r.json()["config"]["service_token_set"] is True and "test-service-token" not in r.text  # never the secret


# collected and run by pytest
def test_v1_routes_require_the_service_token():  # only the backend may call /v1
    body = {"query": "How many days of annual leave?", "user": who("erin")}  # a valid body
    assert client.post("/v1/ask", json=body).status_code == 401  # no header
    assert client.post("/v1/ask", json=body, headers={"X-Service-Token": "guess"}).status_code == 401  # wrong token
    assert client.get("/metrics").status_code == 401  # metrics too
    assert client.get("/v1/admin/stats").status_code == 401  # admin too
    assert client.post("/v1/ask", json=body, headers=H).status_code == 200  # right token


# collected and run by pytest
def test_same_question_different_users():  # identity decides the answer
    carol = ask("carol", FALCON)  # CFO
    erin = ask("erin", FALCON)  # intern
    assert "310 million" in carol["answer"] and carol["citations"][0]["chunk_id"] == "fin-004#0"  # cited
    assert erin["refused"] and erin["citations"] == []  # refusal
    assert "fin-004" not in str(erin) and "Falcon Acquisition" not in str(erin)  # no existence leak


# collected and run by pytest
def test_response_is_an_allow_list():  # internal state never leaves the service
    for user, q in (("erin", FALCON), ("erin", "When are team lunches held?")):  # a refusal and a flagged page
        body = ask(user, q)  # response
        assert set(body) == {"query_id", "answer", "citations", "refused", "cached", "audit_hash", "timings"}  # fields
        assert "PWNED" not in str(body) and "denied" not in str(body)  # nothing about hidden or poisoned content


# collected and run by pytest
def test_cache_is_scoped_per_permission_set():  # same question, different scopes
    routes.cache().clear()  # start empty
    q = "What are the standard vendor payment terms?"  # finance-only document
    first = ask("bob", q)  # computed
    again = ask("bob", q)  # same scope -> cached
    erin = ask("erin", q)  # other scope -> computed, and refused
    assert not first["cached"] and again["cached"] and first["answer"] == again["answer"]  # reused
    assert again["query_id"] != first["query_id"] and again["audit_hash"] != first["audit_hash"]  # audited anew
    assert not erin["cached"] and "net 45" not in erin["answer"]  # never served across scopes
    assert not ask("erin", q)["cached"]  # refusals are never cached


# collected and run by pytest
def test_stream_emits_steps_then_the_answer():  # SSE for the live progress view
    body = {"query": "How many days of annual leave do full-time employees get?", "user": who("erin")}  # question
    with client.stream("POST", "/v1/ask/stream", json=body, headers=H) as r:  # stream
        assert r.headers["content-type"].startswith("text/event-stream")  # SSE
        text = "".join(r.iter_text())  # whole stream
    assert "event: step" in text and '"label": "Re-checking permissions"' in text  # progress events
    assert text.rstrip().split("\n\n")[-1].startswith("event: answer") and "24 days" in text  # answer last


# collected and run by pytest
def test_documents_list_follows_the_acl():  # the user's view of the corpus
    erin = client.post("/v1/documents", json={"user": who("erin")}, headers=H).json()  # intern
    carol = client.post("/v1/documents", json={"user": who("carol")}, headers=H).json()  # CFO
    erin_ids = {d["doc_id"] for d in erin["documents"]}  # visible to erin
    assert "hr-001" in erin_ids and "fin-004" not in erin_ids and "gx-hr-001" not in erin_ids  # filtered
    assert "fin-004" in {d["doc_id"] for d in carol["documents"]}  # the CFO sees the memo
    hidden = client.post("/v1/documents/fin-004", json={"user": who("erin")}, headers=H)  # not allowed
    missing = client.post("/v1/documents/nope-999", json={"user": who("erin")}, headers=H)  # does not exist
    assert hidden.status_code == missing.status_code == 404 and hidden.json() == missing.json()  # same answer
    page = client.post("/v1/documents/fin-004", json={"user": who("carol")}, headers=H).json()  # allowed
    assert page["chunks"][0]["chunk_id"] == "fin-004#0" and "310 million" in page["chunks"][0]["text"]  # the text


# collected and run by pytest
def test_request_body_is_validated():  # malformed requests never reach the graph
    assert client.post("/v1/ask", json={"query": "x", "user": who("erin")}, headers=H).status_code == 422  # too short
    assert client.post("/v1/ask", json={"query": "annual leave"}, headers=H).status_code == 422  # no identity
    # a user without tenant/groups/clearance is rejected by validation (422) before any search runs
    assert client.post("/v1/ask", json={"query": "annual leave", "user": {"id": "x"}}, headers=H).status_code == 422


# collected and run by pytest
def test_admin_routes():  # the admin console's data
    ask("bob", "What is the cloud spend cap for Q3?")  # at least one answer in the audit log
    stats = client.get("/v1/admin/stats", headers=H).json()  # index, graph, cache, safety
    assert stats["index"]["documents"] == 27 and stats["graph"]["nodes"] > 0  # whole corpus + graph
    assert stats["safety"]["post_filter_denials"] == 0  # the pre-filter has no bug
    verify = client.get("/v1/admin/audit/verify", headers=H).json()  # chain
    assert verify["chain_ok"] and verify["entries"] > 0  # intact
    recent = client.get("/v1/admin/audit/recent", params={"n": 3}, headers=H).json()["entries"]  # newest first
    assert len(recent) == 3 and recent[0]["seq"] > recent[1]["seq"]  # ordered
    assert client.post("/v1/admin/cache/clear", headers=H).status_code == 200  # cache emptied
    ing = client.post("/v1/admin/ingest", json={}, headers=H).json()  # incremental re-index
    assert ing["stats"]["skipped"] == 27  # nothing changed -> every document skipped
    assert client.post("/v1/admin/eval", headers=H).status_code == 202  # started in the background
    deadline = time.time() + 120  # generous for slow CI machines
    while client.get("/v1/admin/eval", headers=H).json().get("running") and time.time() < deadline:  # poll
        time.sleep(0.2)  # wait
    ev = client.get("/v1/admin/eval", headers=H).json()  # result
    assert ev["error"] is None and ev["report"]["gates"]["passed"]  # every safety gate passed


# used here by test_background_check_recreates_without_requests, test_deleted_data_dir_comes_back_while_running
def _private_data_dir(monkeypatch, tmp_path):
    """A data dir for one test, seeded and indexed like a fresh start (the session's data dir stays untouched)."""
    from core import reset_all  # caches
    from core.bootstrap import ensure_ready  # seed + index

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))  # private folder
    monkeypatch.setenv("VECTOR_DIR", str(tmp_path / "data" / "vectors"))  # vectors inside it
    reset_all()  # re-read the env
    ensure_ready()  # what start-up does
    return tmp_path / "data"  # the folder the test deletes


# collected and run by pytest
def test_deleted_data_dir_comes_back_while_running(monkeypatch, tmp_path):  # the next request repairs ai/data first
    from core import reset_all  # caches
    from core.bootstrap import missing  # completeness check

    data = _private_data_dir(monkeypatch, tmp_path)  # running service with its data
    erin = who("erin")  # the backend's identity (the backend does not read ai/data)
    try:  # always restore the caches below
        shutil.rmtree(data)  # the user deletes ai/data; the service keeps running
        q = {"query": "How many days of annual leave do full-time employees get?", "user": erin}  # a request
        body = client.post("/v1/ask", json=q, headers=H).json()  # the middleware repairs ai/data first
        assert "24 days" in body["answer"]  # served from the rebuilt index
        assert missing() == [] and len(list((data / "corpus").glob("*.md"))) == 27  # folder complete again
        assert (data / "graph" / "kb.json").exists() and (data / "users.json").exists()  # graph + users too
    finally:  # always restore the settings for the next test
        reset_all()  # caches


# collected and run by pytest
def test_background_check_recreates_without_requests(monkeypatch, tmp_path):  # nobody calls the service
    from core import reset_all  # caches
    from core.bootstrap import missing  # completeness check

    data = _private_data_dir(monkeypatch, tmp_path)  # running service with its data
    datawatch.start(0.1)  # FOLDER_CHECK_SECONDS=0.1
    try:  # always restore the caches below
        shutil.rmtree(data)  # deleted
        deadline = time.time() + 15  # generous for slow CI machines
        while missing() and time.time() < deadline:  # wait for the background thread
            time.sleep(0.05)  # short pause
        assert missing() == [] and (data / "vectors" / "kb.json").exists()  # recreated without a request
    finally:  # always stop the background check and restore the settings
        datawatch.stop()  # end the thread
        reset_all()  # caches
