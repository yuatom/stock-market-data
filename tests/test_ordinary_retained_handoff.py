from datetime import datetime, timezone
import json
import pytest
from scripts import ordinary_retained_handoff as H

RUN='901'
DAY='2026-11-30'
PIN='a'*40
STORE='b'*40
NOW=datetime.fromisoformat('2026-11-30T12:12:00+00:00')


def verify_docs(run=RUN):
    return [dict(id=int(run),run_attempt=1,head_branch='main',head_sha=PIN,
        event='schedule',path=H.CALLER,repository=dict(id=H.COMPUTE_ID,full_name=H.COMPUTE),
        referenced_workflows=[dict(path=H.COMPUTE+'/'+H.CALLEE+'@'+PIN,sha=PIN)]),
        dict(total_count=1,jobs=[dict(run_id=int(run),head_sha=PIN,
            steps=[dict(name=H.VERIFY_STEP,status='completed',conclusion='success',
                        completed_at='2026-11-30T12:11:59Z')])])]


def test_single_signal_has_no_private_pin_or_price_and_204_only():
    called=[]
    def http(method,path,*,token=None,payload=None):
        called.append((method,path,token,payload));return 204,b''
    body=H.payload(RUN,DAY,PIN,STORE)
    assert H.send_signal(body,'SYNTHETIC_TOKEN',request=http)
    method,path,token,doc=called.pop()
    assert (method,path,token)==('POST','/repos/'+H.STORE+'/dispatches','SYNTHETIC_TOKEN')
    assert set(doc)=={'event_type','client_payload'}
    assert doc['client_payload']==body and set(body)=={'run','commitment'}
    assert PIN not in json.dumps(doc) and STORE not in json.dumps(doc)
    def bad(*args,**kwargs):
        called.append(1);raise OSError('SYNTHETIC_TOKEN')
    assert not H.send_signal(body,'SYNTHETIC_TOKEN',request=bad)
    assert called==[1]


def test_only_exact_successful_public_verify_is_good():
    def request(method,path,*,token=None,payload=None):
        assert method=='GET' and token is None and payload is None
        path_suffix='/attempts/1'
        assert path in {f'/repos/{H.COMPUTE}/actions/runs/{RUN}{path_suffix}',
                        f'/repos/{H.COMPUTE}/actions/runs/{RUN}{path_suffix}/jobs?per_page=30'}
        return 200,json.dumps(docs[int('/jobs' in path)]).encode()
    docs=verify_docs()
    assert H.verify_public_run(RUN,PIN,NOW,request=request)
    docs[1]['jobs'][0]['steps'][0]['conclusion']='failure'
    assert not H.verify_public_run(RUN,PIN,NOW,request=request)
    docs=verify_docs()
    docs[0]['head_sha']='c'*40
    assert not H.verify_public_run(RUN,PIN,NOW,request=request)
    docs=verify_docs()
    docs[1]['total_count']=31
    assert not H.verify_public_run(RUN,PIN,NOW,request=request)


def test_receiver_reuses_actual_intake_parser_and_never_creates_tag(tmp_path):
    from scripts import retained_price_only_slots as S
    remote,repo=(tmp_path/k for k in ('bare','checkout'))
    for p in (remote,repo):p.mkdir()
    S.val(remote,'init','-q','--bare','-b','main')
    S.val(repo,'init','-qb','main');S.val(repo,'remote','add','origin',str(remote))
    S.val(repo,'commit','-qm','initial','--allow-empty')
    orig=S.val(repo,'rev-parse','HEAD')
    prefix=f'collector-state/{DAY[:7]}/{DAY}-previous_session_eod-'
    expected_id=f'scheduled-{DAY}-previous_session_eod'
    diag=prefix+S.sha((RUN+'-1').encode())[:16]+'-conflicts.json'
    mf=prefix+S.sha(expected_id.encode())[:16]+'-publication.json'
    a=repo/S.ROOT/diag;a.parent.mkdir(parents=True)
    a.write_bytes(S.encode(dict(schema_version=1,trade_date=DAY,compute_sha=PIN,store_input_sha=orig,
        diagnostic_authority='non_authoritative_conflict_evidence',
        ordinary_target_progress=dict(accounting_et_date=DAY,target_eod_session='2026-11-27'),
        invocation=dict(repository=H.COMPUTE,workflow='Market Data Collector',event='schedule',
                        mode='previous_session_eod',run_id=RUN,run_attempt='1',invocation_id=RUN+'-1'))))
    (repo/S.ROOT/mf).write_bytes(S.encode(dict(schema_version=1,trade_date=DAY,request_id=expected_id,
        stage='previous_session_eod',required_outputs=[dict(path=diag,blob_sha=S.blob(a.read_bytes()))])))
    S.val(repo,'add','data');S.val(repo,'commit','-qm','ordinary publication')
    actual=S.val(repo,'rev-parse','HEAD')
    S.val(repo,'push','-q','origin','main')
    calls=[]
    def valid(run,pin,clock):
        calls.append((run,pin,clock))
        return True
    data=H.payload(RUN,DAY,PIN,actual)
    before=S.val(remote,'show-ref')
    assert H.bind_receiver(repo,data,PIN,NOW,verify_run=valid) is None
    assert S.val(remote,'show-ref')==before and not calls
    S.val(repo,'push','-q','origin',actual+':'+S.TAG+actual)
    before=S.val(remote,'show-ref')
    got=H.bind_receiver(repo,data,PIN,NOW,verify_run=valid)
    assert got['primary_commit']==actual and got['run_id']==RUN
    assert got['publication']['durability_ref']==S.TAG+actual
    assert calls==[(RUN,PIN,NOW)] and S.val(remote,'show-ref')==before
    assert H.bind_receiver(repo,data,PIN,NOW,verify_run=lambda *_:False) is None
    assert H.bind_receiver(repo,data,H.S.ZERO,NOW,verify_run=valid) is None
    # An unrelated later commit cannot become the primary just by sending
    # a commitment to it. The original digest remains legitimate if the
    # complete required publication is unchanged on the tagged single line.
    S.val(repo,'commit','-qm','later unrelated','--allow-empty')
    later=S.val(repo,'rev-parse','HEAD')
    S.val(repo,'push','-q','origin','main',later+':'+S.TAG+later)
    later_read=H.bind_receiver(repo,data,PIN,NOW,verify_run=valid)
    assert later_read['primary_commit']==actual and later_read['store_head']==later
    assert H.bind_receiver(repo,H.payload(RUN,DAY,PIN,later),PIN,NOW,verify_run=valid) is None
