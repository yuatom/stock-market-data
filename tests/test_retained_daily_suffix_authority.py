from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256

import pytest
from scripts import retained_daily_suffix_authority as a
from scripts import retained_price_only_slots as s

B,HEAD,OLD,TAG='1'*40,'2'*40,'3'*40,'4'*40
NOW=datetime(2026,12,4,4,0,tzinfo=timezone.utc)
GOOD=dict(schema=1,kind=a.KIND,compute=HEAD,store_repository_id=a.STORE_ID,store_base=B,
    valid_from='2026-12-04T03:00:00Z',valid_until='2026-12-04T05:00:00Z',nonce='f'*64,
    source=dict(accounting_day='2026-12-03',private_store=TAG,compute=OLD,origin_control='5'*40,source_run=1,sibling_run=2),
    targets=[dict(symbol='AAA',index_blob='6'*40,dates=['2026-12-01','2026-12-02'])])
def bound(doc, **kwargs):
    raw=s.encode(doc)
    key=sha256(a.DOMAIN+raw).hexdigest()
    return a.bound_scope(raw,key,**({'compute':HEAD,'current_store':B,'current_time':NOW}|kwargs))

def test_bound_scope():
    assert bound(GOOD)==GOOD
    for override in [{'compute':'7'*40},{'current_store':'8'*40},{'current_time':datetime(2026,12,4,12,tzinfo=timezone.utc)}]:
        with pytest.raises(ValueError): bound(GOOD,**override)

@pytest.mark.parametrize('mutation', [
 lambda x:x['targets'].append(deepcopy(x['targets'][0])),
 lambda x:x['targets'][0]['dates'].append('2026-12-03'),
 lambda x:x['source'].update(sibling_run=True),
 lambda x:x['source'].update(source_run=2),
 lambda x:x.update(valid_until='2026-12-06T05:00:00Z'),
 lambda x:x.update(provider='not allowed'),
])
def test_scope_escapes_hold(mutation):
    bad=deepcopy(GOOD); mutation(bad)
    with pytest.raises(ValueError): bound(bad)

def test_only_first_owner_main_attempt():
    env=dict(GITHUB_ACTIONS='true',GITHUB_EVENT_NAME='workflow_dispatch',
        GITHUB_REPOSITORY=a.REPOSITORY,GITHUB_REPOSITORY_ID=str(a.REPOSITORY_ID),GITHUB_ACTOR=a.OWNER[0],
        GITHUB_ACTOR_ID=str(a.OWNER[1]),GITHUB_TRIGGERING_ACTOR=a.OWNER[0],GITHUB_REF='refs/heads/main',
        GITHUB_WORKFLOW_REF=f'{a.REPOSITORY}/{a.WORKFLOW}@refs/heads/main',GITHUB_RUN_ATTEMPT='1',
        GITHUB_SHA=HEAD,GITHUB_WORKFLOW_SHA=HEAD,GITHUB_RUN_ID='42')
    actor=dict(login=a.OWNER[0],id=a.OWNER[1])
    repo=dict(id=a.REPOSITORY_ID,full_name=a.REPOSITORY,fork=False)
    run=dict(id=42,run_attempt=1,event='workflow_dispatch',head_branch='main',head_sha=HEAD,
        workflow_id=a.WORKFLOW_ID,path=a.WORKFLOW,status='in_progress',actor=actor,
        triggering_actor=actor,head_repository=repo,repository=repo)
    assert a.runner_scope(env,run,HEAD,HEAD)=='42'
    for change in [dict(run_attempt=2),dict(workflow_id=1),dict(triggering_actor=dict(login=a.OWNER[0],id=1)),
                   dict(head_repository=repo|{'fork':True})]:
        with pytest.raises(ValueError): a.runner_scope(env,run|change,HEAD,HEAD)
    with pytest.raises(ValueError): a.runner_scope(env,run,OLD,HEAD)
    with pytest.raises(ValueError): a.runner_scope(env|{'GITHUB_EVENT_NAME':'push'},run,HEAD,HEAD)
