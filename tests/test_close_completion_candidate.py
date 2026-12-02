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


def test_live_collector_only_attempts_exact_receipt_gap_and_keeps_unselected_missing(tmp_path):
    import contextlib
    import io
    from unittest.mock import patch
    import collect_market_data as entry
    import market_data_collection as runtime
    from scripts import close_symbol_attempt as attempts
    from test_close_recovery_claim import pair
    from test_live_close_collection_integration import LiveCloseCollectionIntegrationTest

    _, (previous, sibling) = pair(tmp_path)
    case = LiveCloseCollectionIntegrationTest()
    case.setUp()
    store = tmp_path / "seed"
    store.mkdir()
    case.seed(store, ("SOXX", "SPY"))
    verified, _ = run_fixture()
    from dataclasses import replace
    verified = replace(verified, trade_date=case.DATE)
    prior = attempts.reserve(previous, trade_date=case.DATE, symbol="SPY",
                             run_id="998", authority=lambda: True)
    assert prior is attempts.Attempt.NEW_GRANT

    def cas(*, mode, trade_date, target_symbols):
        return attempts.reserve(sibling, trade_date=trade_date, symbol=target_symbols[0],
                                run_id="9876", authority=lambda: True).value
    permit = C.bind_symbols(verified, current=lambda: True, permit=cas)
    args = ["--mode", "close_retry", "--trade-date", case.DATE, "--store-root", str(store)]
    output = io.StringIO()
    with (patch.object(runtime, "fetch_nasdaq_regular", return_value=(case.facts("SOXX"), {})) as primary,
          patch.object(runtime, "fetch_twelve_regular") as fallback,
          contextlib.redirect_stdout(output)):
        rc = entry._run_live_close(args, close_symbol_permit=permit, close_symbol_limit=verified.empty_symbols)
    assert rc == 0
    assert [call.args[0] for call in primary.call_args_list] == ["SOXX"]
    fallback.assert_not_called()
    result = json.loads(output.getvalue())
    assert result["snapshot_written"] and result["snapshot_missing"] == ["SPY"]


def test_exact_runner_prepare_uses_pinned_paths_and_writes_private_receipt(tmp_path, monkeypatch):
    from scripts import close_completion_hosted as H
    from dataclasses import asdict
    env, event = fixture()
    ready, _ = run_fixture()
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event, indent=2), encoding="utf-8")
    env.update(RUNNER_TEMP=str(tmp_path), GITHUB_EVENT_PATH=str(event_path),
               CLOSE_COMPLETION_RECOVERY_ENABLED="true", MARKET_DATA_STORE_INPUT_SHA=STORE)
    compute, store = tmp_path / "compute", tmp_path / "store"
    monkeypatch.setattr(H.git_store, "val", lambda path, *_: PIN if path==compute else STORE)
    engine = Mock(return_value=ready)
    monkeypatch.setattr(H.candidate, "prepare", engine)
    assert H.prepare_local(env, compute, store, now=NOW) == ready
    args, kwargs = engine.call_args
    assert args == (env, event) and kwargs["compute_pin"] == PIN and kwargs["store_pin"] == STORE
    assert H.load(env, now=NOW) == ready
    assert H.git_store.parse((tmp_path / H.STATE).read_bytes()) == (
        asdict(ready) | {"run_id": env["GITHUB_RUN_ID"], "empty_symbols": list(ready.empty_symbols)}
    )


def test_twelve_transport_rechecks_after_wait_and_does_not_consume_on_rollover(monkeypatch, tmp_path):
    import pytest
    import market_data_collection as runtime
    from market_data_collectors import load_yaml
    from scripts.close_completion_hosted import window_current

    ready, _ = run_fixture()
    access = load_yaml("config/market-data-collector-access.yaml")
    config = load_yaml("config/market-data-store.yaml")
    monkeypatch.setenv("TWELVE_DATA_API_KEY", "fake-offline")
    clock = [NOW]
    def wait(*args, **kwargs):
        clock[0] = datetime.fromisoformat("2026-12-01T00:00:01-05:00")
    monkeypatch.setattr(runtime.base, "wait_for_twelve_budget", wait)
    send = Mock(side_effect=AssertionError("must not send across ET midnight"))
    consume = Mock(side_effect=AssertionError("no credit without transport"))
    monkeypatch.setattr(runtime.base, "_http_json", send)
    monkeypatch.setattr(runtime.base, "consume_twelve_credit", consume)
    guard = lambda: window_current(ready, now=clock[0], current=lambda: True,
                                   trade_date=ready.trade_date, start_et="15:45", end_et="16:00")
    assert guard()
    with pytest.raises(runtime.CloseTransportHeld):
        runtime.fetch_twelve_regular("SOXX","etf",ready.trade_date,"15:45","16:00",
                                     store_root=tmp_path, config=config, access=access, transport_guard=guard)
    assert not guard() and not send.called and not consume.called


def test_exact_budget_only_delta_uses_real_git_and_rejects_extra_paths(tmp_path):
    from dataclasses import replace
    import subprocess
    import pytest
    from scripts import close_completion_hosted as H
    from market_data_collectors import load_yaml

    subprocess.run(["git","init","-q",str(tmp_path)],check=True)
    def git(*args):
        return subprocess.check_output(["git","-C",str(tmp_path),"-c","user.name=Fixture",
                                        "-c","user.email=test@example.invalid",*args],text=True).strip()
    git("commit","--allow-empty","-qm","base")
    ready, _ = run_fixture()
    ready = replace(ready, store_pin=git("rev-parse","HEAD"))
    day = ready.trade_date
    path = tmp_path / f"data/market-data/collector-state/{day[:7]}/{day}-twelve-data-budget.json"
    cfg=load_yaml("config/market-data-store.yaml")
    assert H.budget_only_delta(tmp_path, ready, config=cfg) is False
    path.parent.mkdir(parents=True)
    value={"schema_version":1,"trade_date":day,"credits":1,"minutes":{"2026-11-30T22:12Z":1}}
    path.write_bytes(H.git_store.encode(value))
    assert H.budget_only_delta(tmp_path, ready, config=cfg) is True
    git("add", ".")
    git("commit","-qm","previous spent credit")
    ready = replace(ready, store_pin=git("rev-parse","HEAD"))
    value["credits"]=2
    value["minutes"]["2026-11-30T22:12Z"]=2
    path.write_bytes(H.git_store.encode(value))
    assert H.budget_only_delta(tmp_path, ready, config=cfg) is True
    beside=path.parent/"not-the-ledger.json"
    beside.write_text("{}")
    with pytest.raises(RuntimeError):
        H.budget_only_delta(tmp_path, ready, config=cfg)
    beside.unlink()
    value["credits"]=3
    path.write_bytes(H.git_store.encode(value))
    with pytest.raises(RuntimeError):
        H.budget_only_delta(tmp_path, ready, config=cfg)


def test_budget_only_publisher_retains_ledger_without_any_market_snapshot(tmp_path):
    from dataclasses import replace
    import subprocess
    from build_store_publication_manifest import build_manifest
    from push_proof_store_commit import push_exact, verify_exact_output_closure
    from verify_store_publication import verify_publication
    from scripts import close_completion_hosted as H
    from market_data_collectors import load_yaml
    from test_close_recovery_claim import pair

    remote, (checkout, _) = pair(tmp_path)
    def git(*args):
        return subprocess.check_output(["git","-C",str(checkout),"-c","user.name=Fixture",
                                        "-c","user.email=fixture@example.invalid",*args],text=True).strip()
    git("commit","--allow-empty","-qm","base")
    git("push","-q","origin","HEAD:refs/heads/main")
    ready, _ = run_fixture()
    base = git("rev-parse","HEAD")
    ready = replace(ready, store_pin=base)
    day = ready.trade_date
    root = checkout/"data/market-data"
    ledger = root/"collector-state"/day[:7]/f"{day}-twelve-data-budget.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_bytes(H.git_store.encode({"schema_version":1,"trade_date":day,"credits":1,
                                          "minutes":{"2026-11-30T22:12Z":1}}))
    assert H.budget_only_delta(checkout, ready, config=load_yaml("config/market-data-store.yaml"))
    output = tmp_path/"collector-result"
    output.write_text(json.dumps({"mode":"close_retry","snapshot_written":False}),encoding="utf-8")
    manifest = build_manifest(store_root=root,result_file=output,request_id="close-completion-1234",
                              trade_date=day,stage="close_completion_budget_only").relative_to(checkout).as_posix()
    git("add","data/market-data")
    git("commit","-qm","credit usage only")
    candidate = git("rev-parse","HEAD")
    verify_exact_output_closure(checkout,base,candidate,manifest)
    assert push_exact(checkout,base,candidate,attempts=1)["push_attempts"] == 1
    durable=verify_publication(checkout,candidate,required_manifest=manifest)
    assert durable["verified_changed_paths"]==2
    assert [row["path"] for row in durable["verified_required_outputs"]]==[ledger.relative_to(checkout).as_posix()]
    assert not (root/"snapshots").exists()
