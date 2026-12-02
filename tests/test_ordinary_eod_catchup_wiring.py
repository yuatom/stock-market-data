"""Catch-up uses a separate no-PRE-wait workflow and the real ordinary collector."""
from datetime import datetime
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import market_data_collectors as C
from scripts import market_data_store as M
from scripts import retained_price_only_slots as S
from scripts.build_store_publication_manifest import build_manifest
from test_ordinary_eod_occurrence import repos
from test_ordinary_eod_pre_origin import fixture, DAY, NOW, PIN, ORIGINAL, SIBLING, iso

ROOT=Path(__file__).resolve().parents[1]


def runtime_step(name):
    workflow=yaml.safe_load((ROOT/'.github/workflows/market-data-collector-runtime.yml').read_bytes())
    return next(s for s in workflow['jobs']['collect']['steps'] if s['name']==name)


def test_separate_caller_uses_existing_runtime_and_default_is_off():
    p=ROOT/'.github/workflows/ordinary-eod-after-premarket.yml'
    assert p.exists(), 'completed PRE requires its own nonblocking caller'
    caller=yaml.safe_load(p.read_bytes())
    branch_display=yaml.safe_load((ROOT/'config/control-branch-dispatcher.yml').read_bytes())['name']
    registered_display=yaml.safe_load((ROOT/'.github/workflows/market-data-collector.yml').read_bytes())['name']
    assert caller[True]=={'workflow_run':dict(workflows=[branch_display,registered_display],
        types=['completed'],branches=['collector-requests'])}
    j=caller['jobs']['catchup']
    assert j['uses']=='./.github/workflows/market-data-collector-runtime.yml'
    c=caller['jobs']['classify']
    assert j['needs']=='classify' and j['if']=="needs.classify.outputs.classification == 'premarket'"
    assert 'ORDINARY_EOD_PRE_CATCHUP_ENABLED' in c['if']
    assert 'secrets' not in c and 'secrets.' not in str(c)
    assert c['steps'][0]['with']=={'ref':'${{ github.sha }}','persist-credentials':False}
    assert c['steps'][-1]['run'].endswith('ordinary_eod_pre_catchup.py classify')
    assert set(j['secrets'])=={'MARKET_DATA_STORE_TOKEN','TWELVE_DATA_API_KEY'}
    assert j['with']=={'trigger_kind':'ordinary_pre_catchup'}
    source=runtime_step('Checkout exact default source for PRE catch-up')
    assert source['with']['ref']=='${{ github.sha }}' and source['with']['persist-credentials'] is False
    original=runtime_step('Authenticate original PRE control without Store access')
    collect=runtime_step('Collect qualified facts into private Store checkout')
    persist=runtime_step('Persist private Store only')
    verify=runtime_step('Verify durable Store publication')
    assert 'ordinary_pre_catchup' in original['if']
    assert not any('SECRET' in k or 'TOKEN' in k for k in original['env'])
    assert 'ordinary_pre_catchup' in collect['env']['SCHEDULED_ORDINARY_EOD']
    assert 'export PYTHONPATH="$PWD:$PWD/scripts"' in collect['run']
    assert 'ordinary_eod_pre_catchup.py publish' in persist['run']
    assert '--required-manifest' in verify['run']


def test_real_ordinary_collector_produces_distinct_closure_after_one_claim(tmp_path,repos,monkeypatch):
    from scripts import ordinary_eod_pre_catchup as P
    origin,store,other=repos
    head,doc,_,api,control=fixture(repos)
    stable=store/S.ROOT
    bar=dict(trade_date='2026-11-25',open=10,high=12,low=9,close=11,volume=5)
    M.append_daily_bars(stable,provider='twelve_data_basic',symbol='IWM',asset_class='etf',
        series_semantics='daily_regular_ohlcv',bars=[bar])
    S.val(store,'add','--',S.ROOT);S.val(store,'commit','-qm','synthetic prior market data')
    base=S.val(store,'rev-parse','HEAD')
    S.val(store,'push','-q','origin','main',base+':'+S.TAG+base)
    event=dict(action='completed',repository=dict(doc['repository']),
        workflow=dict(id=P.O.CONTROL_WORKFLOW_ID,name=P.O.CONTROL_WORKFLOW_NAME,path=P.O.H.CALLER),
        workflow_run=dict(doc))
    env=dict(GITHUB_ACTIONS='true',GITHUB_REPOSITORY=P.O.H.COMPUTE,
        GITHUB_REPOSITORY_ID=str(P.O.H.COMPUTE_ID),GITHUB_EVENT_NAME='workflow_run',
        GITHUB_REF='refs/heads/main',GITHUB_WORKFLOW_REF=P.O.H.COMPUTE+'/'+P.O.SIBLING_WORKFLOW+'@refs/heads/main',
        GITHUB_SHA=PIN,GITHUB_RUN_ID=SIBLING,GITHUB_RUN_ATTEMPT='1')
    state=tmp_path/'runner';state.mkdir()
    marker=P.resolve(event,env,pin=PIN,now=NOW,read_control=control,request=api)
    assert marker is not None
    marker_file=state/P.STATE_FILE
    P.write_binding(marker_file,marker)
    assert P.load_binding(marker_file,env=env,pin=PIN,now=NOW)==marker
    for k,v in env.items():
        monkeypatch.setenv(k,v)
    monkeypatch.setenv('GITHUB_WORKFLOW',P.O.SIBLING_WORKFLOW_NAME)
    monkeypatch.setenv('TWELVE_DATA_API_KEY','')
    monkeypatch.setenv('MARKET_DATA_COMPUTE_SHA',PIN)
    monkeypatch.setenv('MARKET_DATA_STORE_INPUT_SHA',base)
    monkeypatch.setenv('MARKET_DATA_REQUEST_ID',P.request_id(marker))
    monkeypatch.setenv('ORDINARY_PRE_ORIGIN_FILE',str(marker_file))
    monkeypatch.setenv('RUNNER_TEMP',str(state))
    monkeypatch.setattr(P.O.H,'_clock',lambda: NOW)
    config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
            'twelve_data_daily':{'history_outputsize':500,'bootstrap_minimum_records':1,
                                 'settlement_maturity':{'minimum_next_day_et':'07:00'}}}}
    requested=[]
    monkeypatch.setattr(C,'fetch_twelve_daily',lambda *a,**k: requested.append(a))
    args=dict(store=store,base=base,marker=marker,run_id=SIBLING,clock=lambda:NOW,
        universe={'IWM':('etf',None)},config=config,verify_origin=lambda:True)
    assert P.admit(**args)=='reserved'
    assert P.admit(**args)=='existing'
    result=C.collect_previous_session_eod(trade_date=DAY,store_root=stable,
        watchlist={'core_watchlist':['IWM'],'instruments':{'IWM':{'symbol':'IWM','asset_class':'etf'}}},
        completeness={},config=config,access={},scheduled_target_guard=True,now_et=NOW)
    assert requested==[]
    assert result['ordinary_final_price_states']['IWM']=='verified_gap'
    actual=json.loads((stable/result['result_state_path']).read_text())
    assert actual['ordinary_pre_origin']==marker['origin']
    assert actual['invocation']['event']=='workflow_run'
    output=state/'result';output.write_text(json.dumps(result))
    m=build_manifest(store_root=stable,result_file=output,request_id=P.request_id(marker),
        trade_date=DAY,stage='previous_session_eod')
    assert m is not None and P.request_id(marker)!=f'scheduled-{DAY}-previous_session_eod'
    assert json.loads(m.read_text())['request_id']==P.request_id(marker)

    from scripts import verify_store_publication as V
    S.val(store,'add','--',S.ROOT);S.val(store,'commit','-qm','fresh isolated ordinary output')
    candidate=S.val(store,'rev-parse','HEAD')
    rel=m.relative_to(stable).as_posix()
    publish=getattr(P,'publish',None)
    assert publish is not None, 'catch-up requires a real expected-old atomic writer'
    assert not publish(store,base,candidate,marker,'collector-state/wrong.json',before_push=lambda:True)
    assert S.remote(store,S.MAIN)==base and S.remote(store,S.TAG+candidate) is None
    assert not publish(store,base,candidate,marker,rel,before_push=lambda:False)
    assert S.remote(store,S.MAIN)==base and S.remote(store,S.TAG+candidate) is None
    # After the real exact-base read but immediately before the physical
    # local push, rewind this private test remote to an older ancestor.
    actual=S.git
    previous=S.val(store,'rev-parse',base+'^')
    def rewind(path,*command,**kwargs):
        if command[0]=='push':
            actual(origin,'update-ref',S.MAIN,previous,base)
        return actual(path,*command,**kwargs)
    with monkeypatch.context() as scoped:
        scoped.setattr(S,'git',rewind)
        assert not publish(store,base,candidate,marker,rel,before_push=lambda:True)
    assert S.remote(store,S.MAIN)==previous and S.remote(store,S.TAG+candidate) is None
    S.val(origin,'update-ref',S.MAIN,base,previous)
    assert publish(store,base,candidate,marker,rel,before_push=lambda:True)
    assert S.remote(store,S.MAIN)==candidate and S.remote(store,S.TAG+candidate)==candidate
    verified=V.verify_publication(store,candidate,required_manifest=S.ROOT+rel)
    assert verified['status']=='durability_verified'
    # A new run cannot claim again or push through the completed candidate.
    assert not publish(store,base,candidate,marker,rel,before_push=lambda:True)

    now=datetime.fromisoformat(iso('12:38:00'))
    own=dict(doc, id=int(SIBLING),workflow_id=12345,event='workflow_run',head_branch='main',
            head_sha=PIN,path=P.O.SIBLING_WORKFLOW,name=P.O.SIBLING_WORKFLOW_NAME,
            created_at=iso('12:35:02'),run_started_at=iso('12:35:05'),updated_at=iso('12:37:00'))
    own_job=dict(total_count=1,jobs=[dict(name=P.O.SIBLING_JOB,run_id=int(SIBLING),run_attempt=1,
        head_sha=PIN,status='completed',conclusion='success',started_at=iso('12:35:06'),
        completed_at=iso('12:36:49'),steps=[dict(name=P.O.H.VERIFY_STEP,number=27,
            status='completed',conclusion='success',started_at=iso('12:36:30'),completed_at=iso('12:36:48'))])])
    def all_metadata(method,path):
        if '/'+SIBLING+'/attempts/1' in path:
            return 200,S.encode(own_job if '/jobs' in path else own)
        return api(method,path)
    proof=P.O.verify_distinct_publication(store,run=SIBLING,pin=PIN,publication_commit=candidate,
        workflow_id=12345,now=now,read_control=control,request=all_metadata)
    assert proof and proof['primary_commit']==candidate


def test_modified_workflow_shell_blocks_parse_in_local_bash(tmp_path):
    for name in ('Authenticate original PRE control without Store access',
                 'Claim the PRE sibling ordinary EOD occurrence before requests',
                 'Collect qualified facts into private Store checkout',
                 'Persist private Store only', 'Verify durable Store publication'):
        step=runtime_step(name)
        parsed=subprocess.run(['bash','-n'],input=step['run'],text=True,capture_output=True)
        assert parsed.returncode==0, (name,parsed.stderr)
