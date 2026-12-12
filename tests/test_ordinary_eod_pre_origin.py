"""Origin/independent closure witness, regular Git blobs, no remote HTTP."""
from datetime import datetime
import json

import pytest

from scripts import ordinary_retained_handoff as H
from scripts import retained_price_only_slots as S
from test_ordinary_eod_occurrence import repos


DAY='2026-11-30'
NOW=datetime.fromisoformat(DAY+'T12:36:00+00:00')
PIN='a'*40
ORIGINAL='900'
SIBLING='901'


def iso(hhmmss):
    return DAY+'T'+hhmmss+'Z'


def fixture(repos,pin=PIN,stage="premarket",mode=None):
    _, git, _ = repos
    request = dict(schema_version=1,request_id='synthetic-approved-pre',requested_at=iso('12:33:34'),
        trade_date=DAY,stage=stage,mode=mode or stage,research_repository='yuatom/stock-dairy',
        transaction_id='synthetic-verifiable-pre',research_repository_commit_sha='b'*40,
        market_data_contract_sha=pin,research_universe_resolution_status='resolved',
        personal_state_proof=dict(dynamic_state_read_sha='c'*40,blob_sha='d'*40,state_version=1,
            authority_state='canonical',content_hash_status='unavailable_no_script',content_sha256=None))
    path=git/'requests/collector-request.json';path.parent.mkdir()
    path.write_bytes(S.encode(request));S.val(git,'add','.');S.val(git,'commit','-qm','synthetic control')
    head=S.val(git,'rev-parse','HEAD')
    repo=dict(id=H.COMPUTE_ID,full_name=H.COMPUTE,fork=False)
    actor=dict(id=10399225,login='yuatom')
    doc=dict(id=int(ORIGINAL), name='Market Data Control Dispatcher', path=H.CALLER,
        head_sha=head, head_branch='collector-requests', event='push',run_attempt=1,
        workflow_id=335202210, repository=dict(repo), head_repository=dict(repo), actor=dict(actor),
        triggering_actor=dict(actor), status='completed',conclusion='success',
        created_at=iso('12:34:08'),run_started_at=iso('12:34:08'),updated_at=iso('12:34:56'),
        referenced_workflows=[dict(path=H.COMPUTE+'/'+H.CALLEE+'@main',ref='refs/heads/main',sha=pin)])
    def step(number,name,t):
        return dict(name=name,number=number,status='completed',conclusion='success',
                    started_at=iso(t),completed_at=iso(t))
    jobs=dict(total_count=1,jobs=[dict(id=141852014966,run_id=int(ORIGINAL), run_attempt=1, head_sha=head,
        name='dispatch / collect',status='completed',conclusion='success',started_at=iso('12:34:12'),
        completed_at=iso('12:34:55'),steps=[step(13,'Resolve and validate collector invocation','12:34:21'),
            step(26,H.VERIFY_STEP,'12:34:52')])])
    def api(method,path):
        assert method=='GET' and '/'+ORIGINAL+'/attempts/1' in path
        return 200,S.encode(jobs if '/jobs' in path else doc)
    def control(commit,path):
        return S.read(git,commit,path)
    return head,doc,jobs,api,control


def verify(repos):
    from scripts.ordinary_eod_pre_origin import verify_origin
    head,doc,jobs,api,control=fixture(repos)
    def check():
        return verify_origin(ORIGINAL,head,PIN,now=NOW,read_control=control,request=api)
    return check,doc,jobs


def test_actual_pre_provenance_requires_owner_and_exact_completed_job(repos):
    check,doc,jobs=verify(repos)
    p=check()
    assert p.accounting_day==DAY and p.target=='2026-11-27'
    assert p.binding()['source_run_id']==ORIGINAL
    assert p.binding()['control_blob_sha']
    for target,key,invalid in [
        (doc,'workflow_id',999),(doc,'head_branch','maintenance-requests'),
        (doc,'run_attempt',2),(doc,'event','workflow_dispatch'),(doc,'conclusion','failure'),
        (doc['head_repository'],'fork',True),(doc['actor'],'id',1),
        (doc['triggering_actor'],'id',1),(doc['referenced_workflows'][0],'sha','e'*40),
        (jobs,'total_count',3),(jobs['jobs'][0],'head_sha','e'*40),
        (jobs['jobs'][0], 'name','staged_private_entry'),
        (jobs['jobs'][0]['steps'][1],'conclusion','skipped'),
        (jobs['jobs'][0]['steps'][1],'completed_at',iso('12:36:01')),
    ]:
        saved=target[key];target[key]=invalid
        assert check() is None, (key,invalid)
        target[key]=saved


@pytest.mark.parametrize('override',[{'stage':'open_30m'}, {'mode':'previous_session_eod'},
    {'trade_date':'2026-11-27'},{'market_data_contract_sha':'b'*40},{'transaction_id':''},
    {'requested_at':iso('12:34:59')}])
def test_unrelated_or_stale_control_never_proves_premarket(repos,override):
    from scripts.ordinary_eod_pre_origin import verify_origin
    head,_,_,api,reader=fixture(repos)
    def read_with_invalid_control(commit,path):
        return S.encode(S.parse(reader(commit,path))|override)
    assert verify_origin(ORIGINAL,head,PIN,now=NOW,read_control=read_with_invalid_control,
                         request=api) is None


def test_no_artifacts_or_untrusted_caller_required_to_verify_origin(repos):
    from scripts.ordinary_eod_pre_origin import verify_origin
    head,doc,jobs,api,reader=fixture(repos)
    paths=[]
    def read_only(commit,path):
        paths.append((commit,path))
        return reader(commit,path)
    assert verify_origin(ORIGINAL,head,PIN,now=NOW,read_control=read_only,request=api) is not None
    assert paths==[(head,'requests/collector-request.json')]


def test_distinct_ordinary_closure_requires_original_pre_and_own_current_verify(repos):
    from scripts import ordinary_eod_pre_origin as P
    from scripts import private_writer_single_request as W
    origin,store,_=repos
    head,doc,jobs,api,control=fixture(repos)
    when=datetime.fromisoformat(iso('12:38:00'))
    pre=P.verify_origin(ORIGINAL,head,PIN,now=when,read_control=control,request=api)
    assert pre
    S.val(store,'push','-q','origin','main',head+':'+S.TAG+head)
    assert W.reserve_ordinary_eod_occurrence(store,source='pre_sibling',accounting_day=DAY,
        payload_sha=head,run_id=SIBLING,run_attempt='1',clock=lambda:when,authority=lambda:True)=='reserved'
    request=f'ordinary-pre-catchup-{DAY}-{ORIGINAL}'
    relative_prefix=f'collector-state/{DAY[:7]}/{DAY}-previous_session_eod-'
    diagnostic=relative_prefix+S.sha((SIBLING+'-1').encode())[:16]+'-conflicts.json'
    manifest=relative_prefix+S.sha(request.encode())[:16]+'-publication.json'
    data=dict(schema_version=1,diagnostic_authority='non_authoritative_conflict_evidence',
        trade_date=DAY,compute_sha=PIN,store_input_sha=head,ordinary_pre_origin=pre.binding(),
        ordinary_target_progress=dict(accounting_et_date=DAY,target_eod_session=pre.target),
        invocation=dict(request_id=request,invocation_id=SIBLING+'-1',repository=H.COMPUTE,
            workflow=P.SIBLING_WORKFLOW_NAME,run_id=SIBLING,run_attempt='1',event='workflow_run',
            mode='previous_session_eod'))
    def object_with(content, *, items=None, use_parent=None):
        raw=S.encode(content)
        out=S.encode(dict(schema_version=1,request_id=request,trade_date=DAY,stage='previous_session_eod',
                          required_outputs=items or [dict(path=diagnostic,blob_sha=S.blob(raw))]))
        return S._commit(store, use_parent or head,{S.ROOT+diagnostic:raw,S.ROOT+manifest:out})
    good=object_with(data)
    S.val(store,'push','-q','origin',good+':refs/heads/main',good+':'+S.TAG+good)
    sibling=dict(doc,id=int(SIBLING),event='workflow_run',head_sha=PIN,head_branch='main',
                 workflow_id=12345,name=P.SIBLING_WORKFLOW_NAME,path=P.SIBLING_WORKFLOW,
                 created_at=iso('12:35:02'),run_started_at=iso('12:35:05'),updated_at=iso('12:37:00'))
    step=dict(jobs['jobs'][0]['steps'][1],started_at=iso('12:36:30'),completed_at=iso('12:36:48'))
    sibling_jobs=dict(total_count=1,jobs=[dict(jobs['jobs'][0],run_id=int(SIBLING),head_sha=PIN,
           name=P.SIBLING_JOB,started_at=iso('12:35:06'),completed_at=iso('12:36:49'),steps=[step])])
    calls=[]
    def all_api(method,path):
        calls.append(path)
        if '/'+SIBLING+'/attempts/1' in path:
            return 200,S.encode(sibling_jobs if '/jobs' in path else sibling)
        return api(method,path)
    def prove(commit):
        return P.verify_distinct_publication(store,run=SIBLING,pin=PIN,publication_commit=commit,
          workflow_id=12345,now=when,read_control=control,request=all_api)
    proof=prove(good)
    assert proof and proof['primary_commit']==good and proof['run_id']==SIBLING
    assert any('/'+ORIGINAL+'/attempts/1' in call for call in calls)
    sibling['created_at']=iso('12:34:54')  # PRE Verify passed, but original workflow had not completed.
    assert prove(good) is None
    sibling['created_at']=iso('12:35:02')
    sibling.update(status='in_progress',conclusion=None)
    sibling_jobs['jobs'][0].update(status='in_progress',conclusion=None,completed_at=None)
    assert prove(good)  # same-sibling signal may arrive just after its Verify.
    step['conclusion']='skipped'
    assert prove(good) is None
    step['conclusion']='success'
    # Same Verify step name in a different or mislabeled workflow is not this proof.
    sibling['name']=P.CONTROL_WORKFLOW_NAME
    assert prove(good) is None
    sibling['name']=P.SIBLING_WORKFLOW_NAME
    # Real tagged child with its own manifest but out-of-scope original control blob.
    bad=object_with(data | {'ordinary_pre_origin':pre.binding()|{'control_blob_sha':'f'*40}},use_parent=good)
    S.val(store,'push','-q','origin',bad+':refs/heads/main',bad+':'+S.TAG+bad)
    assert prove(bad) is None


def test_completed_event_uses_only_first_owner_control_run_from_same_repository(repos):
    from scripts import ordinary_eod_pre_origin as P
    head,doc,_,api,control=fixture(repos)
    event=dict(action='completed',repository=dict(doc['repository']),
        workflow=dict(id=335202210,name=P.CONTROL_WORKFLOW_NAME,path=H.CALLER),workflow_run=dict(doc))
    env=dict(GITHUB_ACTIONS='true',GITHUB_REPOSITORY=H.COMPUTE,GITHUB_REPOSITORY_ID=str(H.COMPUTE_ID),
             GITHUB_REF='refs/heads/main',GITHUB_SHA=PIN,GITHUB_RUN_ID=SIBLING,GITHUB_RUN_ATTEMPT='1',
             GITHUB_EVENT_NAME='workflow_run',GITHUB_WORKFLOW_REF=H.COMPUTE+'/'+P.SIBLING_WORKFLOW+'@refs/heads/main')
    fn=getattr(P,'verify_completed_event',None)
    assert fn is not None
    def prove():
        return fn(event,env,pin=PIN,now=NOW,read_control=control,request=api)
    assert prove().control_sha==head
    for target,key,replacement in [(event,'action','requested'),(event['workflow'],'id',999),
            (event['workflow_run'],'event','pull_request'),(event['workflow_run'],'head_sha','e'*40),
            (env,'GITHUB_SHA','f'*40),(env,'GITHUB_REF','refs/heads/other')]:
        saved=target[key];target[key]=replacement
        before=[]
        def forbidden(*args):
            before.append(args)
            raise AssertionError('invalid envelope must not cause an API request')
        assert fn(event,env,pin=PIN,now=NOW,read_control=control,request=forbidden) is None
        if key!='head_sha':
            assert not before
        target[key]=saved


@pytest.mark.parametrize('metadata_name,valid',[('Market Data Control Dispatcher',True),
    ('Market Data Collector',True), ('unrelated workflow',False)])
def test_completion_envelope_accepts_both_observed_labels_but_keeps_workflow_identity(repos,metadata_name,valid):
    from scripts import ordinary_eod_pre_origin as P
    head,doc,_,api,control=fixture(repos)
    event=dict(action='completed',repository=dict(doc['repository']),
        workflow=dict(id=335202210,name=metadata_name,path=H.CALLER),
        workflow_run=dict(doc))
    env=dict(GITHUB_ACTIONS='true',GITHUB_REPOSITORY=H.COMPUTE,
        GITHUB_REPOSITORY_ID=str(H.COMPUTE_ID),GITHUB_EVENT_NAME='workflow_run',
        GITHUB_REF='refs/heads/main',GITHUB_WORKFLOW_REF=H.COMPUTE+'/'+P.SIBLING_WORKFLOW+'@refs/heads/main',
        GITHUB_SHA=PIN,GITHUB_RUN_ID=SIBLING,GITHUB_RUN_ATTEMPT='1')
    def check():
        return P.verify_completed_event(event,env,pin=PIN,now=NOW,read_control=control,request=api)
    assert (check() is not None) is valid
    if valid:
        for key,wrong in [('id',99),('path','.github/workflows/foreign.yml')]:
            before=event['workflow'][key]
            event['workflow'][key]=wrong
            assert check() is None
            event['workflow'][key]=before
        doc['name']='unrelated workflow'
        assert check() is None


@pytest.mark.parametrize('stage,mode,expected', [
    ('premarket', None, 'premarket'), ('close', None, 'not_premarket'),
    ('open_60m', None, 'not_premarket'), ('unrecognized', None, None),
    ('close', 'premarket', None), ('premarket', 'close', None),
])
def test_authenticated_preflight_distinguishes_non_premarket(repos,stage,mode,expected):
    from scripts import ordinary_eod_pre_origin as P
    head,doc,jobs,api,control=fixture(repos,stage=stage,mode=mode)
    event=dict(action='completed',repository=dict(doc['repository']),
        workflow=dict(id=335202210,name=P.CONTROL_WORKFLOW_NAME,path=H.CALLER),workflow_run=dict(doc))
    env=dict(GITHUB_ACTIONS='true',GITHUB_REPOSITORY=H.COMPUTE,GITHUB_REPOSITORY_ID=str(H.COMPUTE_ID),
             GITHUB_REF='refs/heads/main',GITHUB_SHA=PIN,GITHUB_RUN_ID=SIBLING,GITHUB_RUN_ATTEMPT='1',
             GITHUB_EVENT_NAME='workflow_run',GITHUB_WORKFLOW_REF=H.COMPUTE+'/'+P.SIBLING_WORKFLOW+'@refs/heads/main')
    def classify():
        return P.classify_completed_event(event,env,pin=PIN,now=NOW,read_control=control,request=api)
    assert classify()==expected
    assert bool(P.verify_completed_event(event,env,pin=PIN,now=NOW,read_control=control,
                                        request=api)) is (expected=='premarket')
    doc['actor']=dict(id=123,login='other')
    assert classify() is None


@pytest.mark.parametrize('stage,request_time,shift_minutes', [
    ('open_15m', '14:48:34', 135),
    ('open_30m', '15:03:34', 150),
    ('open_60m', '15:33:34', 180),
    ('close', '21:03:34', 510),
    ('premarket', '14:48:34', 135),
])
def test_after_open_classification_cannot_grant_premarket_catchup(
        repos, stage, request_time, shift_minutes):
    from datetime import timedelta
    from scripts import ordinary_eod_pre_origin as P

    head, doc, jobs, api, control = fixture(repos, stage=stage)
    shift = timedelta(minutes=shift_minutes)

    def later(value):
        return (datetime.fromisoformat(value) + shift).isoformat().replace('+00:00', 'Z')

    for key in ('created_at', 'run_started_at', 'updated_at'):
        doc[key] = later(doc[key])
    for job in jobs['jobs']:
        for key in ('started_at', 'completed_at'):
            job[key] = later(job[key])
        for step in job['steps']:
            for key in ('started_at', 'completed_at'):
                step[key] = later(step[key])

    # Commit the adjusted control as a regular Git blob, rather than faking its identity.
    _, git, _ = repos
    payload = json.loads(control(head, P.CONTROL_FILE))
    payload['requested_at'] = iso(request_time)
    (git / P.CONTROL_FILE).write_bytes(S.encode(payload))
    S.val(git, 'add', '--', P.CONTROL_FILE)
    S.val(git, 'commit', '-qm', 'synthetic after-open control')
    head = S.val(git, 'rev-parse', 'HEAD')
    doc['head_sha'] = jobs['jobs'][0]['head_sha'] = head
    event = dict(action='completed', repository=doc['repository'], workflow=dict(
        id=P.CONTROL_WORKFLOW_ID, name=P.CONTROL_WORKFLOW_NAME, path=H.CALLER), workflow_run=doc)
    env = dict(GITHUB_ACTIONS='true', GITHUB_REPOSITORY=H.COMPUTE,
        GITHUB_REPOSITORY_ID=str(H.COMPUTE_ID), GITHUB_REF='refs/heads/main',
        GITHUB_SHA=PIN, GITHUB_RUN_ID=SIBLING, GITHUB_RUN_ATTEMPT='1',
        GITHUB_EVENT_NAME='workflow_run',
        GITHUB_WORKFLOW_REF=H.COMPUTE+'/'+P.SIBLING_WORKFLOW+'@refs/heads/main')
    args = dict(pin=PIN, now=NOW + shift, read_control=control, request=api)
    expected = None if stage == 'premarket' else 'not_premarket'
    assert P.classify_completed_event(event, env, **args) == expected
    assert P.verify_completed_event(event, env, **args) is None
    if stage != 'premarket':
        assert P.classify_completed_event(event, env, **dict(
            args, pin='f'*40)) is None
        jobs['jobs'][0]['steps'][1]['completed_at'] = later(iso('12:36:01'))
        assert P.classify_completed_event(event, env, **args) is None
