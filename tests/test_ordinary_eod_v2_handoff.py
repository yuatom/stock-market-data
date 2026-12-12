"""No network: explicit two-lane event wire and real native Store proof fixtures."""
from datetime import datetime
import json
import os
from pathlib import Path

import pytest
import yaml

from scripts import ordinary_retained_handoff as V1
from scripts import retained_price_only_slots as S
from test_ordinary_eod_occurrence import repos


def test_v2_wire_is_opaque_once_and_not_v1():
    from scripts import ordinary_eod_v2_handoff as V2
    run,day,pin,commit='988','2026-11-30','a'*40,'b'*40
    event=V2.payload(run,day,pin,commit)
    assert set(event)=={'run','commitment'} and event!=V1.payload(run,day,pin,commit)
    calls=[]
    def request(method,path,*,token,payload):
        calls.append((method,path,payload))
        return 204,b''
    assert V2.send_signal(event,'synthetic',request=request)
    assert calls==[('POST',f'/repos/{V1.STORE}/dispatches',
                   {'event_type':'ordinary-eod-pre-catchup-v2','client_payload':event})]
    assert pin not in json.dumps(calls) and commit not in json.dumps(calls)
    assert not V2.send_signal(event|{'chip':pin},'synthetic',request=request)
    assert len(calls)==1
    def uncertain(*a,**k):
        calls.append((a,k))
        raise TimeoutError()
    assert not V2.send_signal(event,'synthetic',request=uncertain)
    assert len(calls)==2


def test_private_workflow_extension_reuses_existing_inactive_lane_or_old_v1():
    before=os.environ.get('TEST_PRIVATE_ORDINARY_V2_ORIGINAL')
    after=os.environ.get('TEST_PRIVATE_ORDINARY_V2_YAML')
    if not before or not after:
        pytest.skip('paired private workflow files not supplied to the public checkout')
    old=yaml.safe_load(Path(before).read_bytes())
    new=yaml.safe_load(Path(after).read_bytes())
    assert old[True]=={'repository_dispatch':{'types':['ordinary-eod-durable-v1']}}
    assert new[True]=={'repository_dispatch':{'types':['ordinary-eod-durable-v1','ordinary-eod-pre-catchup-v2']}}
    assert set(old['jobs'])==set(new['jobs'])
    for key,job in new['jobs'].items():
        assert old['jobs'][key]['permissions']==job['permissions']
        assert 'ORDINARY_RETAINED_PRE_CATCHUP_ENABLED' in job['if']
        assert "github.event.action == 'ordinary-eod-durable-v1'" in job['if']
        assert 'ORDINARY_EOD_PRE_CATCHUP_WORKFLOW_ID' in job['if']
        checkout=next(step for step in job['steps'] if step['name']=='Read only the reviewed Compute verifier')
        assert 'ORDINARY_RETAINED_PRE_CATCHUP_COMPUTE_SHA' in checkout['with']['ref']
        assert "|| vars.ORDINARY_RETAINED_RECEIVER_COMPUTE_SHA" in checkout['with']['ref']


def test_once_receiver_v2_reserves_signs_and_publishes_existing_iwm_scope(tmp_path,monkeypatch,repos):
    import base64
    from scripts import ordinary_eod_v2_handoff as V2
    from scripts import ordinary_eod_pre_origin as O
    from scripts import ordinary_retained_hosted_jobs as J
    from scripts import retained_price_only_source_trust as T
    from scripts import private_writer_single_request as W
    from test_ordinary_eod_pre_origin import fixture as control_fixture, ORIGINAL, SIBLING, iso
    from test_scheduled_retained_close import fixture as lawful_fixture, ACCOUNTING, DAY, OPENSSL, BODY

    root=tmp_path/'authority';root.mkdir()
    store,origin,compute,pin,_,base,_,_,scope=lawful_fixture(root,source_ready=False,hosted_mapping=True)
    now=datetime.fromisoformat(iso('12:38:00'))
    control_sha,doc,job_doc,original_api,read_control=control_fixture(repos,pin=pin)
    pre=O.verify_origin(ORIGINAL,control_sha,pin,now=now,request=original_api,read_control=read_control)
    assert pre
    assert W.reserve_ordinary_eod_occurrence(store,source='pre_sibling',accounting_day=ACCOUNTING,
        payload_sha=control_sha,run_id=SIBLING,run_attempt='1',clock=lambda:now,authority=lambda:True)=='reserved'
    req=f'ordinary-pre-catchup-{ACCOUNTING}-{ORIGINAL}'
    prefix=f'collector-state/{ACCOUNTING[:7]}/{ACCOUNTING}-previous_session_eod-'
    diagnostic=prefix+S.sha((SIBLING+'-1').encode())[:16]+'-conflicts.json'
    manifest=prefix+S.sha(req.encode())[:16]+'-publication.json'
    raw=S.encode(dict(schema_version=1,diagnostic_authority='non_authoritative_conflict_evidence',
          trade_date=ACCOUNTING,compute_sha=pin,store_input_sha=base,ordinary_pre_origin=pre.binding(),
          ordinary_target_progress=dict(accounting_et_date=ACCOUNTING,target_eod_session=DAY),
          invocation=dict(request_id=req,invocation_id=SIBLING+'-1',repository=V1.COMPUTE,
              workflow=O.SIBLING_WORKFLOW_NAME,run_id=SIBLING,run_attempt='1',
              event='workflow_run',mode='previous_session_eod')))
    description=S.encode(dict(schema_version=1,request_id=req,trade_date=ACCOUNTING,
                  stage='previous_session_eod',required_outputs=[dict(path=diagnostic,blob_sha=S.blob(raw))]))
    published=S._commit(store,base,{S.ROOT+diagnostic:raw,S.ROOT+manifest:description})
    S.val(store,'push','-q','origin',published+':refs/heads/main',published+':'+S.TAG+published)
    sibling=dict(doc,id=int(SIBLING),event='workflow_run',head_sha=pin,head_branch='main',workflow_id=12345,
           name=O.SIBLING_WORKFLOW_NAME,path=O.SIBLING_WORKFLOW,
           created_at=iso('12:35:02'),run_started_at=iso('12:35:05'),updated_at=iso('12:37:00'))
    step=dict(job_doc['jobs'][0]['steps'][1],started_at=iso('12:36:30'),completed_at=iso('12:36:48'))
    sibling_job=dict(total_count=1,jobs=[dict(job_doc['jobs'][0],run_id=int(SIBLING),
           head_sha=pin,name=O.SIBLING_JOB,started_at=iso('12:35:06'),completed_at=iso('12:36:49'),steps=[step])])
    def read_actions(method,path):
        if '/'+SIBLING+'/attempts/1' in path:
            return 200,S.encode(sibling_job if '/jobs' in path else sibling)
        return original_api(method,path)
    pending_step = step | {'status':'in_progress','conclusion':None,'completed_at':None}
    running = sibling | {'status':'in_progress','conclusion':None}
    working_job = sibling_job['jobs'][0] | {'status':'in_progress','conclusion':None,'completed_at':None}
    receipt_time = datetime.fromisoformat(iso('12:38:02'))
    def replay(case, *, allow_recheck=True):
        rechecks = []
        sibling_reads = []
        def get(method, path):
            if '/'+SIBLING+'/attempts/1' not in path:
                return original_api(method,path)
            sibling_reads.append(path)
            if '/jobs' not in path:
                proof = running
                if case == 'terminal':
                    proof = sibling | {'status':'completed','conclusion':'failure'}
                if case == 'before_origin_completion':
                    proof = running | {'created_at':iso('12:34:54')}
                return 200,S.encode(proof)
            visible = [step] if case == 'just_visible' and rechecks else [pending_step]
            if case == 'duplicate':
                visible = [pending_step,pending_step]
            if case == 'explicit_failure':
                visible = [step | {'conclusion':'failure'}]
            return 200,S.encode(dict(total_count=1,jobs=[working_job | {'steps':visible}]))
        def recheck():
            rechecks.append(True)
            return receipt_time
        result=O.verify_distinct_publication(store,run=SIBLING,pin=pin,publication_commit=published,
            workflow_id=12345,now=now,read_control=read_control,request=get,
            recheck_pending=recheck if allow_recheck else None)
        if case == 'before_origin_completion':
            assert len(sibling_reads) == 2  # The initial run/jobs pair only.
        return result, len(rechecks)
    assert replay('just_visible')[0] is not None
    assert replay('stays_pending') == (None, 1)
    for invalid in ('duplicate', 'explicit_failure', 'terminal'):
        assert replay(invalid) == (None, 0)
    assert replay('before_origin_completion') == (None, 0)
    assert replay('just_visible', allow_recheck=False) == (None, 0)

    event=V2.payload(SIBLING,ACCOUNTING,pin,published)
    def owner(payload=event, wid=12345):
        return J.Jobs(compute,store,payload,pin,'505',clock=lambda:now,catchup_workflow_id=wid,
                      read_control=read_control,actions_request=read_actions)
    start=S.remote(store,S.MAIN)
    with pytest.raises(Exception):
        owner(V1.payload(SIBLING,ACCOUNTING,pin,published))
    with pytest.raises(Exception):
        owner(wid=12346)
    assert S.remote(store,S.MAIN)==start
    ready=owner().reserve()
    args=tuple(ready[k] for k in ('slot','budget','commitment'))
    assert ready['route']=='acquire' and S.remote(store,S.MAIN)==start
    private_key=bytes.fromhex('302e020100300506032b657004220420'
       '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60')
    sign=J.private_signer(base64.b64encode(private_key),owner().grant['public_key_der'],openssl=OPENSSL)
    attempted=[]
    def fetch(symbol,day,token):
        attempted.append((symbol,day,token))
        return BODY
    meter=lambda token:dict(apiRequests='19',dailyRateLimit='20',apiRequestsDate=ACCOUNTING,extraLimit='0')
    bundle=owner().sign(*args,token='synthetic-key',sign=sign,usage=meter,fetch=fetch)
    assert attempted==[('IWM.US',DAY,'synthetic-key')]
    monkeypatch.setattr(T,'OPENSSL',OPENSSL)
    monkeypatch.setattr(J.W,'current',lambda:now)
    assert owner().publish('acquire',*args,bundle=bundle)=='published'
    out=S.remote(store,S.MAIN)
    assert S.remote(store,S.TAG+out)==out and S.val(origin,'rev-parse','main^')==published
    record=S.parse(S.read(origin,out,S.ROOT+S.record_path(scope,scheduled=True)))
    assert record['purpose']=='prior_session_close_only' and record['symbol']=='IWM' and 'volume' not in record
    with pytest.raises(Exception):
        owner().reserve()
    assert len(attempted)==1


def test_private_spooled_signal_is_not_read_when_off_or_unregistered_and_not_retried_after_ack_loss(tmp_path,monkeypatch):
    from scripts import ordinary_eod_v2_handoff as V2
    from scripts import ordinary_eod_pre_origin as O
    from test_ordinary_eod_pre_origin import DAY, NOW, PIN, ORIGINAL, SIBLING, iso
    env=dict(GITHUB_ACTIONS='true',GITHUB_REPOSITORY=V1.COMPUTE,GITHUB_REPOSITORY_ID=str(V1.COMPUTE_ID),
        GITHUB_EVENT_NAME='workflow_run',GITHUB_REF='refs/heads/main',GITHUB_RUN_ATTEMPT='1',
        GITHUB_RUN_ID=SIBLING,GITHUB_SHA=PIN,RUNNER_TEMP=str(tmp_path),
        GITHUB_WORKFLOW_REF=V1.COMPUTE+'/'+O.SIBLING_WORKFLOW+'@refs/heads/main',
        MARKET_DATA_STORE_TOKEN='synthetic')
    marker=dict(schema_version=1,accounting_day=DAY,target_session='2026-11-27',compute_pin=PIN,run_id=SIBLING,
            origin=dict(kind='verified_original_premarket_control_v1',source_run_id=ORIGINAL,control_sha='c'*40,
                        control_blob_sha='d'*40,verified_at=iso('12:34:52'),completed_at=iso('12:34:56')))
    V2.C.write_binding(tmp_path/V2.C.STATE_FILE,marker)
    path=tmp_path/V2.SIGNAL
    V2.C.write_binding(path,V2.payload(SIBLING,DAY,PIN,'b'*40))
    monkeypatch.setattr(V1,'_clock',lambda:NOW)
    called=[]
    def uncertain(*a,**k):
        called.append(k['payload'])
        assert not path.exists()
        raise TimeoutError('no accepted ACK')
    with pytest.raises(Exception):
        V2.send(env,request=uncertain)
    assert path.is_file() and not called
    env['ORDINARY_EOD_PRE_CATCHUP_SIGNAL_ENABLED']='true'
    with pytest.raises(Exception):
        V2.send(env,request=uncertain)
    assert path.is_file() and not called
    env['ORDINARY_EOD_PRE_CATCHUP_WORKFLOW_ID']='12345'
    assert not V2.send(env,request=uncertain)
    with pytest.raises(Exception):
        V2.send(env,request=uncertain)
    assert len(called)==1 and not path.exists()


def test_v2_sender_is_after_its_own_durable_verify_and_is_separately_off():
    root=Path(__file__).resolve().parents[1]
    steps=yaml.safe_load((root/'.github/workflows/market-data-collector-runtime.yml').read_bytes())['jobs']['collect']['steps']
    tags={step['name']:n for n,step in enumerate(steps)}
    a=tags['Verify durable Store publication']
    b=tags['Prepare verified PRE sibling opaque handoff']
    c=tags['Announce verified PRE sibling ordinary EOD to private Store']
    assert a<b<c
    for s in (steps[b],steps[c]):
        assert all(token in s['if'] for token in ("ORDINARY_EOD_PRE_CATCHUP_SIGNAL_ENABLED == 'true'",
            "inputs.trigger_kind == 'ordinary_pre_catchup'","steps.durable_publication.outcome == 'success'"))
        assert not any('EODHD' in name or 'SIGNING' in name for name in s['env'])
