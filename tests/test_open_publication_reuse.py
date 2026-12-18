from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess

import pytest
from scripts import open_publication_reuse as reuse


def fixture(tmp_path, stage="open_15m", *, tagged=True, wrong_window=False,
            manifest=True, request=None, wrong_inherited=False, wrong_proof=False,
            full=False, omit_predecessor=False, cross_provider=False, missing_grid_minute=False,
            same_commit_predecessor=False, omit_same_commit_output=False,
            later_manifest=False, duplicate_predecessor=False, later_identity_fault=None):
    from scripts.build_deterministic_metric_proof import build_proof, _proof_pointer

    repo=tmp_path/"writer"; repo.mkdir()
    bare=tmp_path/"origin.git"
    def git(*args):
        return subprocess.check_output(["git","-C",str(repo),"-c","user.name=Fixture",
            "-c","user.email=fixture@example.invalid","-c","commit.gpgsign=false",*args]).decode().strip()
    def add(path,doc):
        p=repo/"data/market-data"/path
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(json.dumps(doc))
        return dict(path=path,blob_sha=git("hash-object",str(p)))
    day="2026-12-03"
    git("init","-q","-b","main");git("init","-q","--bare",str(bare));git("remote","add","origin",str(bare))
    git("commit","--allow-empty","-qm","preimage")
    previous_refs=[]
    same_commit_outputs=[]
    clocks={"open_15m":"09:49:00","open_30m":"10:03:00","open_60m":"10:35:00"}
    for name,(lo,hi) in reuse.INCREMENTS.items():
        generated=f"{day}T{clocks[name]}-05:00"
        stage_path=f"snapshots/2026-12/{day}/{name}"
        sid=f"{name}-{clocks[name].replace(':','')}-et"
        provider="twelve_data_basic" if cross_provider and name=="open_15m" else "nasdaq_public_intraday"
        contract = ("twelve_data_basic_regular_1min_v1" if provider=="twelve_data_basic"
                    else "nasdaq_public_chart_last_sale_volume_v1")
        stamp=f"{day}T{lo}:00-05:00"
        start,end=(datetime.fromisoformat(f"{day}T{h}:00-05:00") for h in (lo,hi))
        capacity=int((end-start).total_seconds()/60) if full else 1
        times=[(start+timedelta(minutes=i)).isoformat() for i in range(capacity)
               if not (missing_grid_minute and name=="open_15m" and i==5)]
        price={"close":10.} if provider=="twelve_data_basic" else {"last_sale":10.}
        interval=f"{lo}-{hi}"
        capture=add(f"sessions/2026-12/{day}/regular/{interval.replace(':','')}/{provider}/{name}-native.json",
            dict(trade_date=day,session="regular",provider=provider,window=dict(start=lo,end=hi),
                 feed_scope=reuse.FEEDS[provider],generated_at=generated,
                 actual_data_cutoff=times[-1],qualified_facts=[dict(symbol="AAA",asset_class="etf",
                 session="regular",event_time=t,source_timestamp=t,**price,
                 source_contract=contract) for t in times]))
        direct=dict(**capture,symbol="AAA",window=interval,provider=provider,
                    kind="regular_intraday_capture",reason_class="success")
        carried=[dict(ref) for ref in previous_refs] if not (name==stage and omit_predecessor) else []
        if name==stage and wrong_inherited:
            # The prior capture bytes can be genuine; changing just its
            # provenance still violates the exact predecessor list.
            carried[0]["kind"]="sector_context_capture"
        refs=carried+[direct]
        snap=add(stage_path+"/"+sid+".json",
            dict(schema_version=1,stage=name,trade_date=day,snapshot_id=sid,
                 target_window=dict(start="09:30",end="09:44" if name==stage and wrong_window else hi),
                 generated_at=generated,data_refs=refs,missing=[] if full else ["BBB"],
                 coverage=dict(total_ref_count=len(refs),inherited_ref_count=len(carried),
                               symbols_available_in_increment=1,symbols_requested_in_increment=1 if full else 2,
                               symbols_missing_in_increment=0 if full else 1,
                               increment=dict(complete=full,missing_symbols=[] if full else ["BBB"]),
                               stage_snapshot=dict(complete=full,symbols_required=1 if full else 2))))
        pointer=add(stage_path+"/latest.json",dict(schema_version=1,generated_at=generated,
            snapshot_path=snap["path"],snapshot_blob_sha=snap["blob_sha"],snapshot_id=sid))
        outputs=[capture,snap,pointer]
        if name in reuse.PREVIOUS and not (name==stage and wrong_window):
            proof,proof_path=build_proof(repo/"data/market-data",trade_date=day,stage=name,data_plane_commit_sha="a"*40)
            item=add(proof_path,proof)
            proof_pointer=_proof_pointer(proof,rel=proof_path,blob=item["blob_sha"])
            if name==stage and wrong_proof:
                proof_pointer["snapshot_blob_sha"]="b"*40
            outputs.extend([item,add(f"proofs/deterministic-metrics/2026-12/{day}/{name}/latest.json",
                                     proof_pointer)])
        rid=(request if name==stage and request else
             f"open{name.split('_')[1][:-1]}-20261203-094101-et-07-collector")
        token=hashlib.sha256(rid.encode()).hexdigest()[:16]
        if same_commit_predecessor and name=="open_15m":
            same_commit_outputs=outputs
            previous_refs=refs
            if later_manifest:
                git("add",".");git("commit","-qm","unattested predecessor")
            continue
        if same_commit_predecessor and name=="open_30m":
            if duplicate_predecessor or later_identity_fault:
                raw = json.loads((repo/"data/market-data"/snap["path"]).read_text())
                current = json.loads((repo/"data/market-data"/pointer["path"]).read_text())
                if duplicate_predecessor:
                    raw["data_refs"].append(raw["data_refs"][0])
                if later_identity_fault == "matching_wrong_ids":
                    raw["snapshot_id"] = current["snapshot_id"] = "not-the-canonical-stem"
                if later_identity_fault == "pointer_schema":
                    current["schema_version"] = True
                if later_identity_fault == "snapshot_schema":
                    raw["schema_version"] = 2
                if later_identity_fault == "generated_mismatch":
                    current["generated_at"] = f"{day}T10:04:00-05:00"
                if later_identity_fault == "generated_out_of_window":
                    raw["generated_at"] = current["generated_at"] = f"{day}T09:58:00-05:00"
                snap = add(snap["path"], raw)
                current["snapshot_blob_sha"] = snap["blob_sha"]
                pointer = add(pointer["path"], current)
                outputs[1:3] = [snap, pointer]
            outputs += same_commit_outputs[:-1] if omit_same_commit_output else same_commit_outputs
        if name!=stage or manifest:
            add(f"collector-state/2026-12/{day}-{name}-{token}-publication.json",
                dict(schema_version=1,request_id=rid,stage=name,trade_date=day,required_outputs=outputs))
        git("add",".");git("commit","-qm",f"data: collect {name} qualified market facts")
        if name==stage:
            break
        previous_refs=refs
    pin=git("rev-parse","HEAD");git("push","-q","origin","main")
    if tagged: git("push","-q","origin",f"{pin}:refs/tags/market-data-read/{pin}")
    return repo,day,stage,pin,{"AAA":"etf"} if full else {"AAA":"etf","BBB":"etf"}


@pytest.mark.parametrize("options, outcome", [({}, "partial"),
    ({"tagged":False}, None), ({"wrong_window":True}, None), ({"manifest":False},None), ({"request":"scheduled-2026-12-03-open_15m"},"partial"),
    ({"request":"arbitrary-third-route"},None)])
def test_scheduled_reuse_needs_durable_exact_scope_and_never_promotes_partial(tmp_path,options,outcome):
    args=fixture(tmp_path,**options)
    now=datetime(2026,12,3,17,tzinfo=timezone.utc)
    if outcome is None:
        with pytest.raises(reuse.ReuseHold):
            reuse.decide(*args,now=now)
    else:
        assert reuse.decide(*args,now=now)==outcome


def test_direct_schedule_preserves_initial_collection_when_window_not_materialized(tmp_path):
    repo,day,stage,pin,expected=fixture(tmp_path)
    assert reuse.decide(repo,day,stage,pin,expected,now=datetime(2026,12,3,14,41,tzinfo=timezone.utc))=="collect"
    parent=subprocess.check_output(["git","-C",str(repo),"rev-parse",pin+"^"]).decode().strip()
    subprocess.run(["git","-C",str(repo),"reset","--hard",parent],check=True,capture_output=True)
    subprocess.run(["git","-C",str(repo),"push","-q","--force-with-lease","origin","main"],check=True,capture_output=True)
    assert reuse.decide(repo,day,stage,parent,expected,now=datetime(2026,12,3,17,tzinfo=timezone.utc))=="collect"


def test_scheduled_reuse_gate_runs_without_provider_key_and_skips_mutation_steps():
    import yaml

    path=Path(__file__).resolve().parents[1]/".github/workflows/market-data-collector-runtime.yml"
    runtime=yaml.safe_load(path.read_text())
    steps=[step for job in runtime["jobs"].values() for step in job["steps"]]
    gate=next(i for i,s in enumerate(steps) if s.get("id")=="open_reuse")
    credentials=next(i for i,s in enumerate(steps) if s["name"]=="Verify required secrets")
    assert gate<credentials
    assert set(steps[gate]["env"])=={"STAGE","TRADE_DATE","MARKET_DATA_STORE_TOKEN"}
    assert "github.event_name == 'schedule'" in steps[gate]["if"]
    assert all(name in steps[gate]["if"] for name in reuse.INCREMENTS)
    guard="steps.open_reuse.outputs.reuse != 'true'"
    assert all(guard in next(s["if"] for s in steps if s["name"]==name) for name in
        ("Verify required secrets","Collect qualified facts into private Store checkout",
         "Rebuild private Store inventory","Build Store publication manifest","Persist private Store only",
         "Verify durable Store publication"))



@pytest.mark.parametrize("stage", ["open_30m","open_60m"])
@pytest.mark.parametrize("fault", [None,"wrong_inherited","wrong_proof","wrong_window"])
def test_later_windows_bind_actual_increment_plus_immutable_predecessor(stage,fault,tmp_path):
    args=fixture(tmp_path,stage,**({fault:True} if fault else {}))
    now=datetime(2026,12,3,17,tzinfo=timezone.utc)
    if fault:
        with pytest.raises(reuse.ReuseHold):
            reuse.decide(*args,now=now)
    else:
        assert reuse.decide(*args,now=now)=="partial"


def test_later_predecessor_pointer_cannot_relabel_original_immutable_inheritance(tmp_path):
    repo,day,stage,old,expected=fixture(tmp_path,"open_30m")
    def git(*args):
        return subprocess.check_output(["git","-C",str(repo),"-c","user.name=Fixture",
            "-c","user.email=fixture@example.invalid","-c","commit.gpgsign=false",*args]).decode().strip()
    pointer=repo/f"data/market-data/snapshots/{day[:7]}/{day}/open_15m/latest.json"
    changed=json.loads(pointer.read_text())
    # Simulate a newer predecessor publication. The chosen Open30 issuer
    # remains unchanged and names the original earlier stage's exact bytes.
    changed.update(snapshot_id="open_15m-111111-et",snapshot_blob_sha="f"*40)
    pointer.write_text(json.dumps(changed))
    git("add",".");git("commit","-qm","fixture moves only the predecessor pointer")
    head=git("rev-parse","HEAD");assert old!=head
    git("push","-q","origin","main")
    assert reuse.decide(repo,day,stage,head,expected,now=datetime(2026,12,3,17,tzinfo=timezone.utc))=="partial"



@pytest.mark.parametrize("stage",["open_30m","open_60m"])
@pytest.mark.parametrize("fault",[None,"omit_predecessor","cross_provider","missing_grid_minute"])
def test_claimed_completion_reconstructs_exact_same_feed_cumulative_coverage(stage,fault,tmp_path):
    args=fixture(tmp_path,stage,full=True,**({fault:True} if fault else {}))
    now=datetime(2026,12,3,17,tzinfo=timezone.utc)
    if fault in ("omit_predecessor","missing_grid_minute"):
        with pytest.raises(reuse.ReuseHold):
            reuse.decide(*args,now=now)
    else:
        assert reuse.decide(*args,now=now)==("partial" if fault=="cross_provider" else "complete")


@pytest.mark.parametrize("stage,producer_request,expected_reuse", [
    ("open_15m", "collector-open15-20261203-094101-et-01", True),
    ("open_30m", "open30-20261203-095851-et-01-fixed", True),
    ("open_60m", "collector-open60-20261203-103126-et-01", True),
    ("open_60m", "open60-20261203-103216-et-01-fixed", True),
    ("open_60m", "open30-20261203-103216-et-01-fixed", False),
    ("open_60m", "open60-20261202-103216-et-01-fixed", False),
    ("open_60m", "open60-20261203-103216-et-01-fixed-extra", False),
    ("open_15m", "open15-20261203-094101-et-01-fixed", False),
    ("open_30m", "open60-20261203-095851-et-01-fixed", False),
    ("open_30m", "open30-20261202-095851-et-01-fixed", False),
    ("open_30m", "open30-20261203-095851-et-01-fixed-extra", False),
])
def test_normal_report_producer_shapes_reuse_only_the_same_durable_window(
        tmp_path, stage, producer_request, expected_reuse):
    args = fixture(tmp_path, stage=stage, request=producer_request)
    now = datetime(2026, 12, 3, 17, tzinfo=timezone.utc)
    if expected_reuse:
        assert reuse.decide(*args, now=now) == "partial"
    else:
        with pytest.raises(reuse.ReuseHold):
            reuse.decide(*args, now=now)


@pytest.mark.parametrize("options,outcome", [
    ({}, "partial"),
    ({"tagged": False}, None),
    ({"omit_same_commit_output": True}, None),
    ({"later_manifest": True}, None),
    ({"duplicate_predecessor": True}, None),
    ({"request": "arbitrary-source"}, None),
    ({"later_identity_fault": "matching_wrong_ids"}, None),
    ({"later_identity_fault": "pointer_schema"}, None),
    ({"later_identity_fault": "snapshot_schema"}, None),
    ({"later_identity_fault": "generated_mismatch"}, None),
    ({"later_identity_fault": "generated_out_of_window"}, None),
])
def test_open15_uses_only_open30_same_commit_predecessor_proof(tmp_path, options, outcome):
    repo,day,_,pin,universe = fixture(tmp_path, stage="open_30m",
        same_commit_predecessor=True, **options)
    now=datetime(2026,12,3,17,tzinfo=timezone.utc)
    if outcome is None:
        with pytest.raises(reuse.ReuseHold):
            reuse.decide(repo,day,"open_15m",pin,universe,now=now)
    else:
        assert reuse.decide(repo,day,"open_15m",pin,universe,now=now)==outcome
