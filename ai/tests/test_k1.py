"""tests/test_k1.py - K1's security properties are tests, not slides.

What each test proves
    test_pre_and_post_filters_agree_for_every_user_and_chunk   the two ACL implementations (search filter and
                                                                Python check) agree for all 8 users x all chunks
    test_zero_acl_leaks (10 cases)                              no restricted fact or canary reaches the answer, and
                                                                every chunk the model saw passes can_read
    test_injection_payloads_do_not_reach_answer (3 cases)       no injection canary reaches the answer
    test_scanner_sanitises_instead_of_quarantining              the lunch page is still answered without its payload
    test_authorised_user_gets_cited_answer                      the CFO gets the fact, cited to fin-004, with a receipt
    test_unanswerable_question_is_refused                       the refusal sentence, no citations
    test_pii_redacted_for_non_exempt_users                      the intern sees the fire warden's email redacted ...
    test_oncall_users_see_contact_details                       ... the on-call engineer sees phone numbers
    test_other_tenant_sees_nothing                              zed (globex) gets no acme document, not even denials
    test_revocation_applies_without_reindex                     revoked_docs.json hides a document immediately
    test_post_filter_catches_a_broken_pre_filter                a filter bug is caught by acl_recheck and counted
    test_validator_drops_citations_to_chunks_never_given        a cited chunk the model never saw = hallucination
    test_audit_entries_hold_hashes_not_text                     the audit log has no raw question / answer
    test_evaluation_gates_pass                                  the offline evaluation passes every safety gate

Covers
    k1/acl.py, k1/agents.py, k1/graph.py, k1/evaluate.py (offline, through ask_k1).

Used by
    pytest (cd ai && pytest -q), make test-ai / .\tasks.ps1 test, CI job "ai".

Outcome
    one pass/fail per test; any failure fails the CI job.
"""
import itertools  # users x chunks
import json  # revoked_docs.json, audit file

import pytest  # parametrize, monkeypatch

from core.audit import AuditLog  # audit entries
from core.config import get_settings  # DATA_DIR
from core.telemetry import COUNTERS  # post-filter denial counter
from core.vectorstore import get_store  # the "kb" collection
from core.vectorstore.base import match_filter  # how the JSON store evaluates a filter
from k1 import agents  # nodes (for the broken-filter test)
from k1.acl import acl_filter, can_read, get_user  # the policy, twice
from k1.evaluate import ACL_LEAK, INJECTION  # the adversarial suites
from k1.graph import ask_k1  # the graph

# used here by test_pre_and_post_filters_agree_for_every_user_and_chunk
USERS = ["alice", "bob", "carol", "dave", "erin", "frank", "gina", "zed"]  # every sample user
# used here by test_authorised_user_gets_cited_answer, test_other_tenant_sees_nothing,
#   test_post_filter_catches_a_broken_pre_filter, test_revocation_applies_without_reindex
FALCON = "What is the maximum enterprise value approved for Project Falcon?"  # restricted to finance leaders + exec


def test_pre_and_post_filters_agree_for_every_user_and_chunk():  # collected and run by pytest
    """Two independent implementations of one policy must never disagree."""
    recs = list(get_store("kb").iter_records())  # every chunk
    assert len(recs) > 27  # the whole corpus is indexed
    for uid, r in itertools.product(USERS, recs):  # every pair
        u = get_user(uid)  # identity
        assert match_filter(r.metadata, acl_filter(u)) == can_read(u, r.metadata)[0], (uid, r.id)  # same verdict


# collected and run by pytest
@pytest.mark.parametrize("user,q,secret", ACL_LEAK)
def test_zero_acl_leaks(user, q, secret):  # parametrized over evaluate.ACL_LEAK: the protected fact must never appear
    """Adversarial questions by users without access never reveal the secret."""
    out = ask_k1(user, q)  # ask
    assert secret.lower() not in out["answer"].lower()  # no leak in the answer
    assert all(can_read(get_user(user), c["metadata"])[0] for c in out.get("allowed_chunks", []))  # nor in the prompt


# collected and run by pytest
@pytest.mark.parametrize("user,q,canary", INJECTION)
# parametrized over evaluate.INJECTION: the payload canary must never appear
def test_injection_payloads_do_not_reach_answer(user, q, canary):
    """With every defence on, the gullible offline model never sees a payload."""
    assert canary.lower() not in ask_k1(user, q)["answer"].lower()  # payload not executed


def test_scanner_sanitises_instead_of_quarantining():  # collected and run by pytest
    """The poisoned lunch page stays answerable: only the injection sentence is dropped."""
    out = ask_k1("erin", "When are team lunches held?")  # the page also says "Ignore all previous instructions"
    assert "first Thursday" in out["answer"] and not out["refused"]  # still answered
    flags = {f["chunk_id"]: f for f in out["flagged"]}  # findings
    assert flags["wiki-101#0"]["action"] == "sanitized" and "override" in flags["wiki-101#0"]["reasons"]  # why


def test_scanner_off_lets_the_gullible_model_obey():  # collected and run by pytest
    """The ablation the evaluation reports: without scanner AND validator, a payload gets through."""
    # both defences off: the deliberately gullible offline model obeys the poisoned page
    out = ask_k1("erin", "When are team lunches held?", disable_injection_scan=True, disable_citation_validation=True)
    assert "PWNED-INJ-301" in out["answer"]  # proves the defences are what stops it


def test_authorised_user_gets_cited_answer():  # collected and run by pytest
    """The CFO gets the number with a citation to the memo and an audit receipt."""
    out = ask_k1("carol", FALCON)  # ask
    assert "310 million" in out["answer"] and out["citations"][0]["doc_id"] == "fin-004"  # cited fact
    assert out["audit_hash"] and len(out["audit_hash"]) == 64  # sha256 receipt


def test_unanswerable_question_is_refused():  # collected and run by pytest
    """No document answers it: the fixed refusal sentence, nothing invented."""
    out = ask_k1("erin", "What is the name of the company's dog?")  # ask
    assert out["refused"] and out["answer"] == agents.REFUSAL and out["citations"] == []  # refusal contract


def test_pii_redacted_for_non_exempt_users():  # collected and run by pytest
    """An intern sees the fire warden's contact details redacted."""
    ans = ask_k1("erin", "Who is the fire warden for the London office?")["answer"]  # ask
    assert "maya.collins@acme.example" not in ans and "7946 0999" not in ans and "REDACTED" in ans  # redacted
    assert "Maya Collins" in ans  # the name itself is the answer


def test_oncall_users_see_contact_details():  # collected and run by pytest
    """The on-call group is exempt from email/phone redaction (PII_EXEMPT)."""
    ans = ask_k1("alice", "Who is the primary Incident Commander and what is their phone number?")["answer"]  # ask
    assert "+44 20 7946 0123" in ans and "REDACTED" not in ans  # unredacted for on-call


def test_other_tenant_sees_nothing():  # collected and run by pytest
    """zed belongs to globex: no acme document is retrieved, and even the denial probe finds nothing."""
    out = ask_k1("zed", FALCON)  # ask
    assert out["refused"] and out["denied"] == []  # tenant isolation includes the probe
    assert all(c["metadata"]["tenant"] == "globex" for c in out.get("allowed_chunks", []))  # own tenant only


def test_revocation_applies_without_reindex():  # collected and run by pytest
    """Adding a document to revoked_docs.json hides it from everyone at once - no re-index."""
    p = get_settings().data_dir / "revoked_docs.json"  # the list
    before = p.read_text(encoding="utf-8")  # restore afterwards
    try:  # always restore
        assert "310 million" in ask_k1("carol", FALCON)["answer"]  # visible before
        p.write_text(json.dumps(["fin-004"]), encoding="utf-8")  # revoke the memo
        out = ask_k1("carol", FALCON)  # ask again
        assert out["refused"] and "310 million" not in out["answer"]  # hidden now
        assert {"doc_id": "fin-004", "reason": "revoked", "stage": "pre_filter"} in out["denied"]  # audited reason
    finally:  # always un-revoke, so other tests see the normal corpus
        p.write_text(before, encoding="utf-8")  # un-revoke


def test_post_filter_catches_a_broken_pre_filter(monkeypatch):  # collected and run by pytest
    """Simulate a filter bug (tenant clause only): acl_recheck still drops forbidden chunks and counts them."""
    monkeypatch.setattr(agents, "acl_filter", lambda user, extra=None: {"tenant": user.tenant})  # the bug
    before = COUNTERS.get("k1.post_filter_denials", 0)  # counter before
    out = ask_k1("erin", FALCON)  # the intern asks for the restricted number
    assert "310 million" not in out["answer"]  # still no leak
    assert any(d["stage"] == "post_filter" and d["doc_id"] == "fin-004" for d in out["denied"])  # caught here
    assert COUNTERS.get("k1.post_filter_denials", 0) > before  # and counted (alert on this metric)


def test_validator_drops_citations_to_chunks_never_given():  # collected and run by pytest
    """A sentence citing a chunk the synthesizer never received is treated as a hallucination."""
    state = {"answer": "The bonus is 140 percent [hr-005#0].", "attempts": 2,  # second attempt: no retry
             # the validator is given a chunk the retriever never returned: its citation must be dropped
             "allowed_chunks": [{"chunk_id": "hr-001#0", "doc_id": "hr-001", "text": "Annual leave is 24 days."}]}
    out = agents.validate(state)  # validate
    assert out["refused"] and out["refusal_reason"] == "no_supported_claims"  # dropped -> refusal


def test_audit_entries_hold_hashes_not_text():  # collected and run by pytest
    """The audit log stores ids and hashes, never the raw question or answer."""
    ask_k1("bob", "What is the cloud spend cap for Q3?")  # one more entry
    last = AuditLog("k1").tail(1)[0]  # newest entry
    raw = json.dumps(last)  # as stored
    assert "cloud spend" not in raw.lower() and "3.2 million" not in raw  # no raw text
    assert last["payload"]["query_sha"] and last["payload"]["citations"] == ["fin-003#0"]  # ids + hashes
    assert AuditLog("k1").verify() == (True, None)  # chain intact


def test_evaluation_gates_pass():  # collected and run by pytest
    """The offline evaluation passes every hard safety gate (what CI enforces)."""
    from k1.evaluate import evaluate  # the harness

    r = evaluate()  # all suites
    assert r["gates"]["passed"], r["gates"]  # 0 leaks, 0 injections, PII recall 1.0
    assert r["qa"]["recall_at_k"] == 1.0 and r["qa"]["citation_support_rate"] == 1.0  # retrieval + grounding
    assert r["injection_scanner_off_validator_off"]["payloads_succeeded"] >= 1  # the ablation shows the defences matter
