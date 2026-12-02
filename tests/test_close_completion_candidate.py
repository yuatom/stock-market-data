import copy
import json
from datetime import datetime
from unittest.mock import Mock

from scripts import close_completion_candidate as C
from test_close_recovery_origin import ACTOR, DOC, PIN, REPO, RUN, SHA, step
from scripts import close_recovery_origin as O

NOW = datetime.fromisoformat("2026-11-30T17:11:00-05:00")
STORE = "1"*40


def fixture():
    workflow = dict(id=335202210, path=O.P.H.CALLER, name=O.P.CONTROL_WORKFLOW_NAME)
    run = copy.deepcopy(RUN) | {"conclusion": "failure"}
    event = dict(action="completed", repository=REPO, workflow=workflow, workflow_run=run)
    env = dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY=O.P.H.COMPUTE,
               GITHUB_REPOSITORY_ID=str(O.P.H.COMPUTE_ID), GITHUB_SHA=PIN,
               GITHUB_WORKFLOW_SHA=PIN, GITHUB_REF="refs/heads/main",
               GITHUB_EVENT_NAME="workflow_run", GITHUB_RUN_ATTEMPT="1",
               GITHUB_WORKFLOW_REF=C.WORKFLOW_REF, GITHUB_RUN_ID="9876",
               CLOSE_RETRY_CUTOVER="2026-11-30@" + PIN)
    return env, event


def run_fixture(change=None, *, now=NOW):
    env, event = fixture()
    source = copy.deepcopy(event["workflow_run"])
    control = copy.deepcopy(DOC)
    job = dict(name=O.P.PRE_JOB, run_id=1234, run_attempt=1, head_sha=SHA, status="completed", conclusion="failure",
               started_at="2026-11-30T22:04:57Z", completed_at="2026-11-30T22:10:25Z",
               steps=[step(O.P.RESOLVE_STEP,1,"05:00","05:04"),
                      step(O.COLLECT_STEP,2,"05:06","09:59","skipped"),
                      step(O.P.H.VERIFY_STEP,3,"10:10","10:20","skipped")])
    if change:
        change(env,event,source,control,job)
    read = Mock(return_value={"full":["SPY"],"partial":["QQQ"],"empty":["SOXX"]})
    def request(method,path):
        assert method=="GET"
        return 200,json.dumps(dict(jobs=[job],total_count=1) if "/jobs?" in path else source).encode()
    result=C.prepare(env,event,compute_pin=PIN,store_pin=STORE,now=now,
        ancestor=lambda a,b:a==b,read_control=lambda *_:json.dumps(control).encode(),
        read_exact_coverage=read,request=request)
    return result, read


def test_holds_only_empty_symbols_of_exact_same_session_stopped_before_provider():
    result, read = run_fixture()
    assert result.trade_date=="2026-11-30" and result.empty_symbols==("SOXX",)
    assert result.original_run_id=="1234" and result.store_pin==STORE
    read.assert_called_once_with(STORE,"2026-11-30")


def test_wrong_route_previous_day_or_attempted_original_cannot_prepare():
    for change in (
        lambda e,v,r,c,j:e.update(GITHUB_RUN_ATTEMPT="2"),
        lambda e,v,r,c,j:e.update(CLOSE_RETRY_CUTOVER=""),
        lambda e,v,r,c,j:r.update(actor=ACTOR|{"id":33}),
        lambda e,v,r,c,j:c.update(mode="premarket",stage="premarket"),
        lambda e,v,r,c,j:j["steps"][1].update(conclusion="failure"),
        lambda e,v,r,c,j:v["workflow_run"].update(head_sha="2"*40),
    ):
        assert run_fixture(change)[0] is None
    assert run_fixture(now=datetime.fromisoformat("2026-12-01T00:01:00-05:00"))[0] is None


def test_event_symbol_cap_cannot_widen_and_requires_same_base():
    from scripts.close_symbol_attempt import Attempt
    origin, _ = run_fixture()
    callback = Mock(return_value=Attempt.NEW_GRANT.value)
    current = Mock(return_value=True)
    guard = C.bind_symbols(origin, current=current, permit=callback)
    for symbol in ("QQQ","SPY"):
        assert guard(mode="close_retry", trade_date=origin.trade_date,
                     target_symbols=(symbol,)) == Attempt.NOT_AUTHORIZED.value
    assert guard(mode="close_retry", trade_date=origin.trade_date,
                 target_symbols=("SOXX",)) == Attempt.NEW_GRANT.value
    current.return_value = False
    assert guard(mode="close_retry", trade_date=origin.trade_date,
                 target_symbols=("SOXX",)) == Attempt.NOT_AUTHORIZED.value
    callback.assert_called_once_with(mode="close_retry", trade_date=origin.trade_date, target_symbols=("SOXX",))


def test_sibling_and_existing_retry_share_real_symbol_ref(tmp_path):
    from scripts import close_symbol_attempt as attempts
    from test_close_recovery_claim import pair
    _, (live, sibling) = pair(tmp_path)
    ready, _ = run_fixture()
    assert attempts.reserve(live, trade_date=ready.trade_date, symbol="SOXX",
                            run_id="999", authority=lambda: True) is attempts.Attempt.NEW_GRANT
    def cas(*, mode, trade_date, target_symbols):
        return attempts.reserve(sibling, trade_date=trade_date, symbol=target_symbols[0],
                                run_id="9876", authority=lambda: True).value
    guard = C.bind_symbols(ready, current=lambda: True, permit=cas)
    assert guard(mode="close_retry", trade_date=ready.trade_date, target_symbols=("SOXX",)) == "existing"


def test_runner_local_receipt_binds_run_day_and_store_and_enrollment(tmp_path):
    from dataclasses import asdict
    import os
    import pytest
    from scripts import close_completion_hosted as H
    env, _ = fixture()
    ready, _ = run_fixture()
    env.update(RUNNER_TEMP=str(tmp_path), MARKET_DATA_STORE_INPUT_SHA=STORE,
               CLOSE_COMPLETION_RECOVERY_ENABLED="true")
    path = tmp_path / H.STATE
    H.ordinary.write_binding(path, asdict(ready) | {"run_id": env["GITHUB_RUN_ID"]})
    assert H.load(env, now=NOW) == ready
    for patch in ({"GITHUB_RUN_ID":"1"},{"MARKET_DATA_STORE_INPUT_SHA":"3"*40},
                  {"CLOSE_COMPLETION_RECOVERY_ENABLED":"false"}):
        with pytest.raises(RuntimeError):
            H.load(env|patch, now=NOW)
    os.chmod(path, 0o644)
    with pytest.raises(RuntimeError):
        H.load(env, now=NOW)


def test_workflow_leaves_existing_paths_unchanged_and_event_persistence_requires_snapshot():
    from pathlib import Path
    import subprocess
    import yaml
    wf = yaml.load(Path(".github/workflows/regular-close-after-completion.yml").read_text(), Loader=yaml.BaseLoader)
    assert set(wf["on"]) == {"workflow_run"}
    assert wf["permissions"] == {"contents":"read"}
    assert "vars.CLOSE_COMPLETION_RECOVERY_ENABLED == 'true'" in wf["jobs"]["close"]["if"]
    runtime = yaml.load(Path(".github/workflows/market-data-collector-runtime.yml").read_text(), Loader=yaml.BaseLoader)
    steps = {s["name"]:s for s in runtime["jobs"]["collect"]["steps"] if "name" in s}
    for name in ("Rebuild private Store inventory", "Build Store publication manifest",
                 "Persist private Store only", "Verify durable Store publication"):
        assert "close_completion_snapshot_written == 'true'" in steps[name]["if"]
    subprocess.run(["bash","-n"], input=steps["Collect qualified facts into private Store checkout"]["run"],
                   text=True, check=True)
