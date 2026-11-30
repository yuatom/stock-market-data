from unittest.mock import patch
import json

import pytest
from scripts import retained_regular_ohlc_dispatch as D
from scripts import retained_price_only_slots as S


def approved_event(tmp):
    pin='a'*40; opaque='e'*64
    path=tmp/'event.json'
    path.write_text(json.dumps({'inputs':{
        'operation':D.OPERATION,'expected_compute_sha':pin,
        'request_json':json.dumps(dict(kind=D.REQUEST_KIND,commitment=opaque))}}))
    env=dict(GITHUB_EVENT_PATH=str(path),GITHUB_EVENT_NAME='workflow_dispatch',GITHUB_REPOSITORY=D.LEGACY.COMPUTE,
        GITHUB_REF='refs/heads/main',GITHUB_ACTOR='yuatom',GITHUB_ACTOR_ID=D.LEGACY.OWNER_ID,
        GITHUB_TRIGGERING_ACTOR='yuatom',GITHUB_RUN_ATTEMPT='1',GITHUB_RUN_ID='456',GITHUB_SHA=pin,
        GITHUB_WORKFLOW_REF=D.LEGACY.WORKFLOW_REF,GITHUB_WORKFLOW_SHA=pin,HISTORICAL_OHLC_OWNER_ROUTE_ENABLED='true')
    return env,pin,opaque,path


def test_exact_owner_event_is_opaque_and_holds_before_private_access(tmp_path):
    env,pin,opaque,path=approved_event(tmp_path)
    assert D.public_request(env)==(pin,'456',opaque)
    for drift in ({'GITHUB_ACTOR_ID':'7'},{'GITHUB_TRIGGERING_ACTOR':'someone_else'},
                  {'GITHUB_REF':'refs/heads/mixed'},{'GITHUB_RUN_ATTEMPT':'2'},
                  {'GITHUB_WORKFLOW_SHA':'b'*40},{'HISTORICAL_OHLC_OWNER_ROUTE_ENABLED':''}):
        with pytest.raises(ValueError):
            D.public_request(env|drift)
    evt=json.loads(path.read_text())
    evt['inputs']['request_json']=json.dumps(dict(kind=D.REQUEST_KIND,commitment=opaque,raw='SECRET_IN_FIXTURE'))
    path.write_text(json.dumps(evt))
    with patch.object(D,'private_identity',side_effect=AssertionError('touched private API')):
        with pytest.raises(ValueError):
            D.public_request(env)


def test_no_registered_key_stops_before_store_identity(tmp_path):
    env,_,_,_=approved_event(tmp_path)
    with patch.object(D.LEGACY,'_source'),patch.object(S,'read',return_value=None), \
         patch.object(S,'val',side_effect=['commit',env['GITHUB_SHA']]), \
         patch.object(D,'private_identity',side_effect=AssertionError('opened private Store')):
        with pytest.raises(S.Hold):
            D.run(tmp_path,tmp_path,env)


def test_workflow_original_jobs_and_precheckout_public_output(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys
    import yaml

    root=Path(__file__).resolve().parents[1]
    path='.github/workflows/reconcile-retained-daily.yml'
    pinned=S.git(root,'show',f'63dfbc058706f9466891657ad331d14aaf72c7c8:{path}').stdout
    before=yaml.safe_load(pinned)
    after=yaml.safe_load((root/path).read_text())
    assert all(after['jobs'][k]==v for k,v in before['jobs'].items())
    job=after['jobs']['reconcile_historical_regular_ohlc']
    assert job['concurrency']==before['jobs']['reconcile']['concurrency']
    assert "vars.HISTORICAL_OHLC_OWNER_ROUTE_ENABLED == 'true'" in job['if']
    assert len(job['steps'])==3 and job['steps'][0]['shell']=='python'
    assert set(job['steps'][2]['env'])=={'HISTORICAL_OHLC_OWNER_ROUTE_ENABLED','MARKET_DATA_STORE_TOKEN'}
    env,sha,opaque,evt=approved_event(tmp_path)
    output=tmp_path/'emit'
    env=os.environ|env|{'GITHUB_OUTPUT':str(output)}
    sandbox=subprocess.run([sys.executable,'-B','-c',job['steps'][0]['run']],env=env,capture_output=True)
    assert sandbox.returncode==0 and output.read_text()==f'compute={sha}\n'
    evt.write_text(evt.read_text().replace(opaque,'FAKE_SECRET_NEVER_EMIT'))
    bad=subprocess.run([sys.executable,'-B','-c',job['steps'][0]['run']],env=env,capture_output=True)
    assert bad.returncode!=0 and b'FAKE_SECRET' not in bad.stdout+bad.stderr
    assert output.read_text()==f'compute={sha}\n'


@pytest.mark.parametrize('mode',['direct_tag','raw_controls','unsigned_transition'])
def test_archived_owner_receipt_routes_fresh_once_then_readback_only(tmp_path,mode):
    from datetime import datetime, timezone
    from test_retained_regular_ohlc_admission import fixture, NOW, OPENSSL
    from test_retained_regular_ohlc_controls_transition import controls
    from scripts import retained_price_only_source_trust as T
    a=D.A
    store,compute,pin,base,item,src,_,sign,doc=fixture(tmp_path,'SOXX')
    archive=doc['source_archive_ref']
    first=base
    transition=None
    if mode!='direct_tag':
        base,transition=controls(store,first)
        doc=doc|{'expected_store_sha':base}
        if mode=='raw_controls':
            doc=doc|{'store_transition':transition}
    permit=sign(doc)
    receipt=dict(schema_version=1,kind=D.REQUEST_KIND,compute_sha=pin,workflow_ref=D.LEGACY.WORKFLOW_REF,
        store_repository_id=D.STORE_ID,store_base=base,trade_date=D.G.DAY,symbol='SOXX',
        valid_from='2026-11-30T12:00:00Z',valid_until='2026-11-30T12:20:00Z',salt='f'*64,
        source=dict(ref=archive,commit=src.commit,raw_blob=src.raw_blob,proof_blob=src.proof_blob),
        staging=dict(base=first,commit=item.commit),
        approval=dict(commit=permit.commit,payload_blob=permit.payload_blob,signature_blob=permit.signature_blob))
    if transition is not None:
        receipt['store_transition']=transition
    sealed=S.encode(receipt)
    opaque=S.sha(D.DOMAIN+sealed)
    roid=S._commit(store,base,{D.RECEIPT:sealed})
    reference=D.RECEIPT_PREFIX+pin+'/'+opaque
    registry={S.MAIN:base,S.TAG+first:first,archive:src.commit,
            D.STAGE_PREFIX+item.commit:item.commit,D.PERMIT_PREFIX+permit.commit:permit.commit,reference:roid}
    attempts=[];writes=[]
    attref=D.once.request_ref('maintenance-requests',D.G.DAY,'historical-regular-ohlc-SOXX')
    def remote(_,ref):
        return registry.get(ref)
    def claim(repo,*,route,request_day,request_id,payload_sha,run_id,authority):
        assert authority() is True and not attempts
        body=S.encode(dict(schema_version=1,identity=dict(route=route,request_day=request_day,request_id=request_id),
                           payload_sha=payload_sha,run_id=run_id))
        rc=S._commit(repo,None,{'request.json':body})
        registry[attref]=rc
        attempts.append(rc)
        return 'reserved'
    def transport(repo,p,*,owner_guard,clock,archive,expected_source):
        assert owner_guard() is True and not writes
        assert registry[S.MAIN]==p.base and registry[archive]==expected_source
        assert p.base==base and p.tagged_input==first
        assert S.val(repo,'rev-list','--parents','-n1',p.commit).split()==[p.commit,base]
        if transition is not None:
            assert S.TAG+base not in registry
        writes.append(p.commit)
        registry.update({S.MAIN:p.commit,S.TAG+p.commit:p.commit,p.claim_ref:p.claim_commit})
        return a.Published('published',p.commit,p.manifest)
    initial=S.val(store,'show-ref')
    with patch.object(S,'remote',side_effect=remote),patch.object(D.once,'reserve',side_effect=claim), \
         patch.object(a,'_publish_prepared',side_effect=transport),patch.object(T,'OPENSSL',OPENSSL):
        ref,oid,inputs,window=D._receipt(store,pin,opaque)
        unknown=S._commit(store,None,{'request.json':b'prior uncertain attempt'})
        registry[attref]=unknown
        with pytest.raises(ValueError):
            D._run_bound(compute,store,pin,'456',ref,oid,inputs,window,clock=lambda:NOW)
        assert not attempts and not writes
        registry.pop(attref)
        if mode=='unsigned_transition':
            with pytest.raises(ValueError):
                D._run_bound(compute,store,pin,'456',ref,oid,inputs,window,clock=lambda:NOW)
            assert not writes and not attempts
            assert S.val(store,'show-ref')==initial
            return
        done=D._run_bound(compute,store,pin,'456',ref,oid,inputs,window,clock=lambda:NOW)
        assert done.status=='published'
        registry.pop(D.STAGE_PREFIX+item.commit)
        registry.pop(D.PERMIT_PREFIX+permit.commit)
        late=datetime(2026,11,30,13,50,tzinfo=timezone.utc)
        replay=D._run_bound(compute,store,pin,'457',ref,oid,inputs,window,clock=lambda:late)
        assert replay.status=='already_published' and replay.commit==done.commit
        other_raw=S.encode(receipt|{'salt':'d'*64})
        other_commitment=S.sha(D.DOMAIN+other_raw)
        other_oid=S._commit(store,base,{D.RECEIPT:other_raw})
        other_ref=D.RECEIPT_PREFIX+pin+'/'+other_commitment
        registry[other_ref]=other_oid
        newref,newoid,other_args,other_window=D._receipt(store,pin,other_commitment)
        with pytest.raises(ValueError):
            D._run_bound(compute,store,pin,'458',newref,newoid,other_args,other_window,clock=lambda:late)
        assert len(attempts)==len(writes)==1
        if transition is not None:
            assert S.TAG+base not in registry
    assert S.val(store,'show-ref')==initial
