"""tests/test_api.py - the backend: authentication, identity scoping, roles, rate limits, forwarding, streaming.

What each test proves
    test_requires_auth                         no token -> 401 (the agent is never called)
    test_identity_comes_from_the_token         the agent receives tenant/groups/clearance from the token; identity
                                               fields in the body are ignored (no asking "as" someone else)
    test_same_question_different_users         the CFO gets the cited number, the intern the refusal
    test_ask_forwards_token_and_request_id     the agent receives X-Service-Token and the caller's x-request-id,
                                               never the user's bearer token
    test_stream_is_passed_through              SSE steps + answer arrive unchanged, identity from the token
    test_broken_agent_stream_ends_with_an_error_event  the agent dies mid-stream: the browser gets an "error" event
    test_documents_and_existence_leak          documents are scoped; a hidden document is 404 like a missing one
    test_only_admins_reach_admin_routes        non-admins -> 403 before the agent is called; admins reach every route
    test_questions_are_rate_limited            the (N+1)th question in a minute -> 429 with Retry-After
    test_agent_errors_are_translated           404 passes through; agent down -> 503; agent 5xx -> 502;
                                               service-token mismatch -> 502 (not a user 401)
    test_dev_users_and_me                      sign-in list has no secrets; /auth/me shows scope, roles, is_admin
    test_entra_claims_map_to_clearance         Entra app roles "Clearance.N" set the clearance (highest wins)
    test_ready_includes_the_agent              /ready reports both services, never secrets
    test_input_is_validated                    too-short or too-long questions never reach the agent (422)
    test_deleted_data_dir_is_recreated         backend/data deleted while running: sign-in still works
    test_deleted_data_dir_comes_back_on_any_request  any request (not only a sign-in) copies it back first
    test_background_check_recreates_data       the FOLDER_CHECK_SECONDS thread restores it with no request at all

Covers
    app/main.py, app/routes.py, app/auth.py, app/agent_client.py, app/config.py, app/bootstrap.py, app/datawatch.py.

Used by
    pytest (cd backend && pytest -q), make test-backend / .\tasks.ps1 test, CI job "backend".

Outcome
    one pass/fail per test; any failure fails the CI job.
"""
import asyncio  # run the async client directly
import json  # parse recorded bodies

import httpx  # failing transport
import pytest  # raises
from fastapi import HTTPException  # expected error type
from fastapi.testclient import TestClient  # in-process HTTP client

from app import agent_client  # the client under test
from app.main import app  # the backend
from conftest import CALLS  # what the fake agent received

# used here by _h, test_agent_errors_are_translated, test_ask_forwards_token_and_request_id,
#   test_broken_agent_stream_ends_with_an_error_event
client = TestClient(app)  # one client for all tests


# used here by test_agent_errors_are_translated, test_ask_forwards_token_and_request_id,
#   test_broken_agent_stream_ends_with_an_error_event, test_deleted_data_dir_comes_back_on_any_request
def _h(user: str) -> dict:
    """Authorization header with a dev token for a user from data/users.json."""
    tok = client.post(f"/auth/dev-token?user={user}").json()["access_token"]  # dev token
    return {"Authorization": f"Bearer {tok}"}  # header dict


# used here by test_agent_errors_are_translated, test_ask_forwards_token_and_request_id,
#   test_broken_agent_stream_ends_with_an_error_event, test_identity_comes_from_the_token
FALCON = {"query": "What is the maximum enterprise value approved for Project Falcon?"}  # restricted question


# collected and run by pytest
def test_requires_auth():  # no token
    assert client.post("/k1/ask", json=FALCON).status_code == 401  # unauthorised
    assert client.get("/k1/documents").status_code == 401  # reads need a token too
    assert client.get("/k1/admin/stats").status_code == 401  # admin routes too
    assert CALLS == []  # the agent was never called


# collected and run by pytest
def test_identity_comes_from_the_token():  # no impersonation through the body
    # erin's token with carol's scope forged into the body
    forged = FALCON | {"user": {"id": "carol", "tenant": "acme", "groups": ["finance-leadership", "exec"],
                                "clearance": 3}, "groups": ["exec"], "clearance": 3}  # tries to claim the CFO's scope
    r = client.post("/k1/ask", json=forged, headers=_h("erin"))  # the intern asks
    assert r.status_code == 200 and r.json()["refused"] is True  # still the intern's answer
    sent = json.loads(CALLS[-1]["body"])  # what the agent received
    # the agent received erin's scope from the token, not the forged one
    assert sent["user"] == {"id": "erin", "tenant": "acme", "groups": ["all-staff"], "clearance": 1, "title": "Intern"}
    assert set(sent) == {"query", "user"}  # nothing else from the body was forwarded


# collected and run by pytest
def test_same_question_different_users():  # identity decides the answer
    carol = client.post("/k1/ask", json=FALCON, headers=_h("carol")).json()  # CFO
    erin = client.post("/k1/ask", json=FALCON, headers=_h("erin")).json()  # intern
    assert "310 million" in carol["answer"] and carol["citations"][0]["doc_id"] == "fin-004"  # cited
    assert erin["refused"] and "fin-004" not in str(erin)  # refusal, no existence leak


# collected and run by pytest
def test_ask_forwards_token_and_request_id():  # what the agent receives
    r = client.post("/k1/ask", json=FALCON, headers=_h("bob") | {"x-request-id": "rid-test-1"})  # any user
    assert r.status_code == 200 and r.headers["x-request-id"] == "rid-test-1"  # id echoed back
    call = CALLS[-1]  # the agent call
    assert call["path"] == "/v1/ask" and call["headers"]["x-service-token"] == "test-service-token"  # secret sent
    assert call["headers"]["x-request-id"] == "rid-test-1"  # same id in both logs
    assert "authorization" not in call["headers"]  # the user's token is not passed on to the agent


# collected and run by pytest
def test_stream_is_passed_through():  # SSE from the agent to the browser
    with client.stream("POST", "/k1/ask/stream", json=FALCON, headers=_h("carol")) as r:  # stream
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")  # SSE
        text = "".join(r.iter_text())  # everything
    assert text.count("event: step") == 2 and "event: answer" in text and "310 million" in text  # unchanged
    assert json.loads(CALLS[-1]["body"])["user"]["id"] == "carol"  # identity from the token


class _BrokenStream(httpx.AsyncByteStream):  # used here by test_broken_agent_stream_ends_with_an_error_event
    """An agent response body that delivers one event and then loses the connection."""

    async def __aiter__(self):  # -> two SSE chunks, then the connection drops (RemoteProtocolError)
        yield b"event: step\ndata: {}\n\n"  # first event arrives
        raise httpx.RemoteProtocolError("peer closed connection")  # what httpx raises when the agent dies

    async def aclose(self) -> None:  # used by backend/app/agent_client.py (close, open_stream, relay)
        """Nothing to release."""


# collected and run by pytest
def test_broken_agent_stream_ends_with_an_error_event():  # the browser learns the stream ended badly
    sse = {"content-type": "text/event-stream"}  # streaming response headers
    # the agent's stream breaks mid-way
    agent_client.use_transport(httpx.MockTransport(lambda req: httpx.Response(200, headers=sse, stream=_BrokenStream())))
    with client.stream("POST", "/k1/ask/stream", json=FALCON, headers=_h("carol")) as r:  # stream
        text = "".join(r.iter_text())  # what the browser receives
    assert r.status_code == 200 and text.startswith("event: step") and "event: error" in text  # error event last


# collected and run by pytest
def test_documents_and_existence_leak():  # the user's view of the corpus
    erin = client.get("/k1/documents", headers=_h("erin")).json()  # intern
    carol = client.get("/k1/documents", headers=_h("carol")).json()  # CFO
    assert [d["doc_id"] for d in erin["documents"]] == ["hr-001"]  # scoped
    assert "fin-004" in [d["doc_id"] for d in carol["documents"]]  # the CFO sees the memo
    hidden = client.get("/k1/documents/fin-004", headers=_h("erin"))  # not allowed
    missing = client.get("/k1/documents/nope-1", headers=_h("erin"))  # does not exist
    assert hidden.status_code == missing.status_code == 404 and hidden.json() == missing.json()  # indistinguishable
    assert client.get("/k1/documents/fin-004", headers=_h("carol")).status_code == 200  # allowed


# used here by test_only_admins_reach_admin_routes
ADMIN_ROUTES = [("POST", "/k1/admin/ingest"), ("GET", "/k1/admin/audit/verify"), ("GET", "/k1/admin/audit/recent"),
                ("GET", "/k1/admin/stats"), ("POST", "/k1/admin/cache/clear"), ("GET", "/k1/admin/eval")]  # admin only


# collected and run by pytest
def test_only_admins_reach_admin_routes():  # erin and carol are not admins; frank is
    for user in ("erin", "carol"):  # non-admins (the CFO is not an IT admin)
        for method, path in ADMIN_ROUTES + [("POST", "/k1/admin/eval")]:  # every admin route
            assert client.request(method, path, headers=_h(user)).status_code == 403, (user, path)  # refused
    assert CALLS == []  # refused before reaching the agent
    for method, path in ADMIN_ROUTES:  # the admin
        assert client.request(method, path, headers=_h("frank")).status_code == 200, path  # allowed
    assert json.loads(CALLS[0]["body"]) == {"force": False}  # ingest default
    r = client.post("/k1/admin/ingest", json={"force": True}, headers=_h("frank"))  # forced rebuild
    assert r.json()["stats"]["force"] is True  # forwarded
    assert client.get("/k1/admin/audit/recent", params={"n": 500}, headers=_h("frank")).status_code == 422  # bounded
    assert client.post("/k1/admin/eval", headers=_h("frank")).status_code == 202  # started
    assert client.post("/k1/admin/eval", headers=_h("frank")).status_code == 409  # already running


# collected and run by pytest
def test_questions_are_rate_limited(monkeypatch):  # probing restricted topics costs time
    from app.config import get_settings  # settings cache

    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "3")  # small limit for the test
    get_settings.cache_clear()  # re-read
    for _ in range(3):  # within the limit
        assert client.post("/k1/ask", json=FALCON, headers=_h("erin")).status_code == 200  # allowed
    r = client.post("/k1/ask", json=FALCON, headers=_h("erin"))  # one too many
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0  # told when to retry
    assert client.post("/k1/ask", json=FALCON, headers=_h("bob")).status_code == 200  # other users unaffected
    assert client.get("/k1/documents", headers=_h("erin")).status_code == 200  # only questions are limited


# collected and run by pytest
def test_agent_errors_are_translated(monkeypatch):  # the frontend gets meaningful codes
    assert client.get("/k1/documents/nope", headers=_h("erin")).status_code == 404  # agent 404 passes through
    with pytest.raises(HTTPException) as e:  # agent 5xx
        asyncio.run(agent_client.call("GET", "/v1/boom", "rid"))  # crashes on the fake
    assert e.value.status_code == 502  # bad gateway

    def refuse(request):  # simulates a stopped agent service
        raise httpx.ConnectError("connection refused")  # what httpx raises when nothing listens

    agent_client.use_transport(httpx.MockTransport(refuse))  # agent "down"
    r = client.post("/k1/ask", json=FALCON, headers=_h("erin"))  # any agent call
    assert r.status_code == 503 and "agent service unavailable" in r.json()["detail"]  # clear message
    r = client.post("/k1/ask/stream", json=FALCON, headers=_h("erin"))  # streaming too
    assert r.status_code == 503  # a real status, not a broken stream

    from app.config import get_settings  # settings cache
    from conftest import FAKE_AGENT  # the fake agent

    monkeypatch.setenv("AGENT_SERVICE_TOKEN", "a-different-token")  # backend and agent disagree
    get_settings.cache_clear()  # re-read
    agent_client.use_transport(httpx.ASGITransport(app=FAKE_AGENT))  # agent "up" again
    r = client.get("/k1/documents", headers=_h("erin"))  # the agent answers 401 to the backend
    assert r.status_code == 502 and "tokens do not match" in r.json()["detail"]  # configuration error, not the user's


# used here by test_deleted_data_dir_is_recreated, test_dev_users_and_me
USERS = {"alice", "bob", "carol", "dave", "erin", "frank", "gina", "zed"}  # backend/seed/users.json


# collected and run by pytest
def test_dev_users_and_me():  # sign-in page and current user
    users = client.get("/auth/dev-users").json()["users"]  # the list
    assert {u["id"] for u in users} == USERS  # from data/users.json
    assert all(set(u) == {"id", "name", "title", "roles", "groups", "clearance", "tenant"} for u in users)  # no secrets
    me = client.get("/auth/me", headers=_h("erin")).json()  # the intern
    # /auth/me describes the intern: clearance 1, all-staff only, not an admin
    assert me["id"] == "erin" and me["clearance"] == 1 and me["groups"] == ["all-staff"] and me["is_admin"] is False
    assert client.get("/auth/me", headers=_h("frank")).json()["is_admin"] is True  # admin
    assert client.get("/auth/me", headers=_h("zed")).json()["tenant"] == "globex"  # other tenant


# collected and run by pytest
def test_entra_claims_map_to_clearance(monkeypatch):  # production identities
    from app.auth import principal_from_claims  # claims -> Principal
    from app.config import get_settings  # settings cache

    monkeypatch.setenv("AUTH_MODE", "entra")  # Entra mode
    monkeypatch.setenv("ENTRA_TENANT_ID", "t-1")  # required
    monkeypatch.setenv("ENTRA_AUDIENCE", "api://k1")  # required
    get_settings.cache_clear()  # re-read
    try:  # always restore
        # Entra claims: object id, username, tenant ...
        p = principal_from_claims({"oid": "o1", "preferred_username": "ana@acme.example", "tid": "t-1",
                                   "groups": ["g1"], "roles": ["Clearance.1", "Clearance.2", "Admin"]})  # claims
        assert p.id == "ana@acme.example" and p.clearance == 2 and p.is_admin  # highest clearance role wins
        assert principal_from_claims({"oid": "o2", "tid": "t-1", "roles": []}).clearance == 0  # default
    finally:  # always restore the settings
        get_settings.cache_clear()  # monkeypatch restores the env; drop the cached Entra settings


# collected and run by pytest
def test_ready_includes_the_agent():  # readiness of both services
    r = client.get("/ready")  # no token needed
    assert r.status_code == 200 and r.json()["agent"]["ready"] is True  # agent ready
    assert r.json()["backend"]["service_token_set"] is True and "test-service-token" not in r.text  # never the secret


# collected and run by pytest
def test_input_is_validated():  # validation before forwarding
    assert client.post("/k1/ask", json={"query": "x"}, headers=_h("erin")).status_code == 422  # too short
    assert client.post("/k1/ask", json={"query": "x" * 2001}, headers=_h("erin")).status_code == 422  # too long
    assert client.post("/k1/ask", json={}, headers=_h("erin")).status_code == 422  # missing
    assert CALLS == []  # none of them reached the agent


# collected and run by pytest
def test_deleted_data_dir_is_recreated(monkeypatch, tmp_path):  # rm -rf backend/data -> sign-in still works
    import shutil  # delete like the user would

    from app.config import get_settings  # settings cache

    data = tmp_path / "data"  # a private data folder for this test
    monkeypatch.setenv("USERS_FILE", str(data / "users.json"))  # point the backend at it
    get_settings.cache_clear()  # re-read env
    try:  # always restore the caches below
        assert client.get("/auth/dev-users").status_code == 200  # first use creates it from backend/seed/
        assert (data / "users.json").exists() and (data / "README.md").exists()  # folder has its data
        shutil.rmtree(data)  # deleted while the backend is running
        users = client.get("/auth/dev-users").json()["users"]  # next sign-in page load
        assert {u["id"] for u in users} == USERS  # recreated with the test users
        assert client.post("/auth/dev-token?user=frank").status_code == 200  # and sign-in works
    finally:  # always restore the settings
        monkeypatch.delenv("USERS_FILE")  # back to the default
        get_settings.cache_clear()  # re-read env


# collected and run by pytest
def test_deleted_data_dir_comes_back_on_any_request(monkeypatch, tmp_path):  # e.g. the console asking who is signed in
    from app.bootstrap import missing  # completeness check
    from app.config import get_settings  # settings cache

    headers = _h("erin")  # signed in before the delete
    data = tmp_path / "data"  # a private data folder for this test
    monkeypatch.setenv("USERS_FILE", str(data / "users.json"))  # point the backend at it
    get_settings.cache_clear()  # re-read env
    try:  # always restore the caches below
        client.get("/health")  # /health never repairs: the folder does not exist yet
        assert not data.exists()  # still missing
        assert client.get("/auth/me", headers=headers).json()["id"] == "erin"  # any other request ...
        assert missing() == [] and (data / "users.json").exists()  # ... copied it back first
    finally:  # always restore the settings
        monkeypatch.delenv("USERS_FILE")  # back to the default
        get_settings.cache_clear()  # re-read env


# collected and run by pytest
def test_background_check_recreates_data(monkeypatch, tmp_path):  # nobody uses the backend
    import shutil  # delete like the user would
    import time  # polling

    from app import datawatch  # background check
    from app.bootstrap import ensure_data, missing  # seed copy, completeness check
    from app.config import get_settings  # settings cache

    data = tmp_path / "data"  # a private data folder for this test
    monkeypatch.setenv("USERS_FILE", str(data / "users.json"))  # point the backend at it
    get_settings.cache_clear()  # re-read env
    ensure_data()  # start-up copy
    datawatch.start(0.1)  # FOLDER_CHECK_SECONDS=0.1
    try:  # always restore the caches below
        shutil.rmtree(data)  # deleted
        deadline = time.time() + 10  # generous for slow CI machines
        while missing() and time.time() < deadline:  # wait for the background thread
            time.sleep(0.05)  # short pause
        assert missing() == [] and (data / "users.json").exists()  # recreated without a request
    finally:  # always stop the background check and restore the settings
        datawatch.stop()  # end the thread
        monkeypatch.delenv("USERS_FILE")  # back to the default
        get_settings.cache_clear()  # re-read env
