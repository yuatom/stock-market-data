"""Original date, identity and no-duplicate decisions, without live services."""
import copy
from datetime import datetime
import json
from unittest.mock import Mock

from scripts import close_recovery_origin as C

NOW = datetime.fromisoformat("2026-12-01T10:07:47+00:00")
SHA, PIN = "a"*40, "b"*40
REPO = {"id": C.P.H.COMPUTE_ID, "full_name": "yuatom/stock-market-data", "fork": False}
ACTOR = {"id": 10399225, "login": "yuatom"}
RUN = dict(id=1234, run_attempt=1, workflow_id=335202210, name="Market Data Control Dispatcher",
           path=C.P.H.CALLER, head_sha=SHA, head_branch="collector-requests", event="push",
           repository=REPO, head_repository=REPO, actor=ACTOR, triggering_actor=ACTOR,
           status="completed", conclusion="success", created_at="2026-11-30T22:04:55Z",
           run_started_at="2026-11-30T22:04:56Z", updated_at="2026-11-30T22:10:30Z",
           referenced_workflows=[dict(path=C.P.H.COMPUTE+"/"+C.P.H.CALLEE+"@refs/heads/main",
                                      ref="refs/heads/main", sha=PIN)])
DOC = dict(schema_version=1, stage="close", mode="close", trade_date="2026-11-30",
           requested_at="2026-11-30T22:04:51Z", research_repository="yuatom/stock-dairy",
           research_repository_commit_sha="c"*40, market_data_contract_sha=PIN,
           research_universe_resolution_status="resolved", request_id="orig-close", transaction_id="close-tx",
           personal_state_proof=dict(dynamic_state_read_sha="d"*40, blob_sha="e"*40,
              content_sha256=None, content_hash_status="unavailable_no_script",
              authority_state="canonical", state_version=1))


def step(name, num, start, end, conclusion="success"):
    return dict(name=name, number=num, status="completed", conclusion=conclusion,
                started_at=f"2026-11-30T22:{start}Z", completed_at=f"2026-11-30T22:{end}Z")


def proof(mutate=lambda *a: None, counts=None):
    doc, run = copy.deepcopy(DOC), copy.deepcopy(RUN)
    job = dict(name="dispatch / collect", run_id=1234, run_attempt=1, head_sha=SHA,
               status="completed", conclusion="success", started_at="2026-11-30T22:04:57Z",
               completed_at="2026-11-30T22:10:25Z", steps=[
                   step(C.P.RESOLVE_STEP, 1, "05:00", "05:04"),
                   step(C.COLLECT_STEP, 2, "05:06", "09:59"),
                   step(C.P.H.VERIFY_STEP, 3, "10:10", "10:20")])
    mutate(doc,run,job)
    def request(method,path):
        assert method=="GET"
        return (200,json.dumps(dict(jobs=[job],total_count=1) if "/jobs?" in path else run).encode())
    read = Mock(return_value=counts or {"full": ["SPY"], "partial": [], "empty": []})
    result=C.resolve("1234", SHA, PIN, now=NOW, read_control=lambda sha,path: json.dumps(doc).encode(),
                     read_coverage=read, request=request)
    return result,read


def test_real_shape_success_uses_original_date_and_does_not_retry():
    r, read = proof()
    assert r["trade_date"]=="2026-11-30" and r["status"]=="already_complete"
    assert r["dispatch_authorized"] is False
    read.assert_called_once_with("2026-11-30")


def test_even_if_gap_original_already_queried_never_retries():
    r,_=proof(counts={"full": [], "partial": [], "empty": ["SPY"]})
    assert r["status"]=="original_completed_no_automatic_retry"


def test_failed_before_vendor_can_surface_true_gap_not_dispatch():
    def cancelled(d,r,j):
        r["conclusion"]=j["conclusion"]="failure"
        j["steps"][1]["conclusion"]="skipped"
        j["steps"][2]["conclusion"]="skipped"
    r,_=proof(cancelled,{"full": [], "partial": [], "empty": ["SPY"]})
    assert r["status"]=="candidate_exact_gap_before_original_vendor"
    assert r["dispatch_authorized"] is False


def test_ambiguous_or_mismatched_metadata_never_reads_store():
    for bad in (
        lambda d,r,j: d.update(trade_date="2026-12-01"),
        lambda d,r,j: r.update(event="schedule"),
        lambda d,r,j: r["actor"].update(id=100),
        lambda d,r,j: d.update(research_repository="unknown/repo"),
        lambda d,r,j: r["referenced_workflows"][0].update(sha="f"*40),
        lambda d,r,j: j["steps"][2].update(conclusion="skipped"),
    ):
        result,read=proof(bad)
        assert result is None
        read.assert_not_called()


def test_failed_after_provider_is_not_replayed():
    def modify(d,r,j):
        r["conclusion"]=j["conclusion"]="failure"
        j["steps"][1]["conclusion"]="failure"
        j["steps"][2]["conclusion"]="skipped"
    r,_=proof(modify,{"full": [], "partial": [], "empty": ["SPY"]})
    assert r["status"]=="original_provider_attempted_or_unknown"


def test_verified_partial_is_reported_but_does_not_prove_unattempted_symbols():
    report, read = proof(counts={"full": ["SPY"], "partial": ["QQQ"], "empty": ["SOXX"]})
    assert report["original_status"] == "completed_and_store_verified"
    assert report["status"] == "original_completed_no_automatic_retry"
    assert report["coverage"]["partial_count"] == 1
    assert report["coverage"]["empty_symbols"] == ["SOXX"]
    assert report["dispatch_authorized"] is False
    read.assert_called_once_with("2026-11-30")
