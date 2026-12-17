"""Read-only verifier for a successful original PRE control request.

This module neither wakes a workflow nor admits provider access. The caller
must use trusted default Compute source, authenticated hosted workflow/job
metadata and an exact Git object reader, never execute the original ref.
"""
from dataclasses import dataclass
from datetime import datetime, time
import re

from scripts import ordinary_retained_handoff as H
from scripts import retained_price_only_slots as S
from scripts.reviewed_equity_calendar import previous_eligible_eod_session

CONTROL_WORKFLOW_ID = 335202210
CONTROL_WORKFLOW_NAME = 'Market Data Control Dispatcher'
# GitHub registry and branch run metadata use different labels for this ID.
CONTROL_COMPLETION_NAMES = (CONTROL_WORKFLOW_NAME, 'Market Data Collector')
CONTROL_BRANCH = 'collector-requests'
CONTROL_FILE = 'requests/collector-request.json'
PRE_JOB = 'dispatch / collect'
RESOLVE_STEP = 'Resolve and validate collector invocation'
OWNER_ID = 10399225
OWNER_LOGIN = 'yuatom'
RESEARCH_REPO = 'yuatom/stock-dairy'
NON_PREMARKET_STAGES = ('open_15m', 'open_30m', 'open_60m', 'close')


@dataclass(frozen=True)
class PreOrigin:
    source_run_id: str
    control_sha: str
    control_blob_sha: str
    compute_pin: str
    accounting_day: str
    target: str
    request_id: str
    verified_at: datetime
    completed_at: datetime

    def binding(self):
        return dict(kind='verified_original_premarket_control_v1',
                    source_run_id=self.source_run_id, control_sha=self.control_sha,
                    control_blob_sha=self.control_blob_sha, verified_at=self.verified_at.isoformat(),
                    completed_at=self.completed_at.isoformat())


def _utc_stamp(value, *, provider=True):
    source = r'Z' if provider else r'(?:Z|[+-](?:0[0-9]|1[0-9]|2[0-3]):[0-5][0-9])'
    S.need(isinstance(value,str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T'
           r'(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,6})?'+source,value))
    return datetime.fromisoformat(value)


def _identity(value, iid, *, label_key, label, fork=None):
    return (type(value) is dict and type(value.get('id')) is int and value['id']==iid and
            value.get(label_key)==label and (fork is None or value.get('fork') is fork))


def _get(path,request):
    status,raw=request('GET',path)
    S.need(status==200 and type(raw) is bytes and 0<len(raw)<=1024*1024)
    return H._json(raw)


def _run_and_jobs(run,request):
    S.need(type(run) is str and H.NUMBER.fullmatch(run))
    base=f'/repos/{H.COMPUTE}/actions/runs/{run}/attempts/1'
    proof=_get(base,request)
    # bool is deliberately not accepted in either hosting identity.
    S.need(type(proof['id']) is int and proof['id']==int(run) and
           type(proof['run_attempt']) is int and proof['run_attempt']==1)
    data=_get(base+'/jobs?per_page=30',request)
    jobs=data['jobs']
    S.need(type(jobs) is list and type(data['total_count']) is int and
           1<=len(jobs)==data['total_count']<=30)
    return proof,jobs


def _unique_job(jobs,run,name,sha):
    matching=[job for job in jobs if job.get('name')==name]
    S.need(len(matching)==1)
    job=matching[0]
    S.need(type(job['run_id']) is int and job['run_id']==int(run) and
           type(job['run_attempt']) is int and job['run_attempt']==1 and job['head_sha']==sha and
           job['status']=='completed' and job['conclusion']=='success')
    return job


def _completed_step(job,name):
    matching=[step for step in job['steps'] if step.get('name')==name]
    S.need(len(matching)==1)
    step=matching[0]
    S.need(step['status']=='completed' and step['conclusion']=='success' and
           type(step['number']) is int and step['number']>0)
    start,end=(_utc_stamp(step[k]) for k in ('started_at','completed_at'))
    S.need(start<=end)
    return step['number'],start,end


def _verified_control(raw,day,pin,created,*,stage="premarket"):
    S.need(type(raw) is bytes and 0<len(raw)<=32768)
    doc=H._json(raw)
    S.need(type(doc) is dict and type(doc['schema_version']) is int and doc['schema_version']==1 and
           stage in ('premarket', *NON_PREMARKET_STAGES) and doc['stage']==doc['mode']==stage and doc['trade_date']==day and
           doc['research_repository']==RESEARCH_REPO and S.oid(doc['research_repository_commit_sha']) and
           doc['market_data_contract_sha']==pin and
           doc['research_universe_resolution_status']=='resolved')
    for key in ('request_id','transaction_id'):
        S.need(type(doc[key]) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',doc[key]))
    stamp=_utc_stamp(doc['requested_at'],provider=False)
    S.need(stamp.astimezone(H.WINDOW).date().isoformat()==day and stamp<=created)
    proof=doc['personal_state_proof']
    S.need(type(proof) is dict and set(proof)=={'dynamic_state_read_sha','blob_sha','state_version',
            'authority_state','content_hash_status','content_sha256'} and
           all(S.oid(proof[key]) for key in ('dynamic_state_read_sha','blob_sha')) and
           type(proof['state_version']) is int and proof['state_version']>0 and
           proof['authority_state'] in ('shadow_pre_cutover','canonical'))
    hash_status=proof['content_hash_status']
    digest=proof['content_sha256']
    S.need((hash_status=='unavailable_no_script' and digest is None) or
           (hash_status=='canonical_sha256' and type(digest) is str and re.fullmatch(r'[0-9a-f]{64}',digest)))
    return doc


def read_exact_control(repo,commit,path):
    """Read a single regular blob from a pre-fetched, independently pinned Git object."""
    S.need(path==CONTROL_FILE and S.oid(commit))
    S.need(S.val(repo,'cat-file','-t',commit)=='commit')
    return S.read(repo,commit,path)


def verify_origin(run,control_sha,pin,*,now,read_control,request=H.request_github,
                  classify_only=False, diagnostic=None):
    """Require original PRE success from exact owner/control/reusable workflow."""
    phase = 'origin_context'
    try:
        S.need(S.oid(control_sha) and S.oid(pin) and now.utcoffset() is not None)
        local=now.astimezone(H.WINDOW)
        # Routing an authenticated completion is not PRE catch-up admission.
        day=local.date().isoformat() if classify_only else H._day(now)
        if not classify_only:
            S.need(local.time()>=time(7,25))
            target=previous_eligible_eod_session(day)
            S.need(target is not None)
        phase = 'origin_run_jobs_read'
        proof,jobs=_run_and_jobs(run,request)
        phase = 'origin_run_identity'
        S.need(type(proof['workflow_id']) is int and proof['workflow_id']==CONTROL_WORKFLOW_ID and
               proof['name']==CONTROL_WORKFLOW_NAME and proof['event']=='push' and
               proof['path'] in (H.CALLER,H.CALLER+'@refs/heads/'+CONTROL_BRANCH) and
               proof['head_sha']==control_sha and proof['head_branch']==CONTROL_BRANCH and
               proof['status']=='completed' and proof['conclusion']=='success')
        for key in ('repository','head_repository'):
            S.need(_identity(proof[key],H.COMPUTE_ID,label_key='full_name',label=H.COMPUTE,fork=False))
        for key in ('actor','triggering_actor'):
            S.need(_identity(proof[key],OWNER_ID,label_key='login',label=OWNER_LOGIN))
        refs=[ref for ref in proof['referenced_workflows'] if ref['path'].split('@',1)[0]==H.COMPUTE+'/'+H.CALLEE]
        S.need(len(refs)==1 and refs[0]['sha']==pin and refs[0]['ref']=='refs/heads/main')
        created,began,updated=(_utc_stamp(proof[k]) for k in ('created_at','run_started_at','updated_at'))
        S.need(created.astimezone(H.WINDOW).date().isoformat()==day)
        phase = 'origin_job_evidence'
        job=_unique_job(jobs,run,PRE_JOB,control_sha)
        n,resolve_start,resolved=_completed_step(job,RESOLVE_STEP)
        m,verify_start,verified=_completed_step(job,H.VERIFY_STEP)
        S.need(n<m and created<=began<=_utc_stamp(job['started_at'])<=resolve_start<=resolved<=
               verify_start<=verified<=_utc_stamp(job['completed_at'])<=updated<=now and
               verified.astimezone(H.WINDOW).date().isoformat()==day)
        phase = 'origin_control_read'
        raw=read_control(control_sha,CONTROL_FILE)
        phase = 'origin_control_validation'
        if classify_only:
            S.need(type(raw) is bytes and 0<len(raw)<=32768)
            source_stage=H._json(raw)['stage']
            _verified_control(raw,day,pin,created,stage=source_stage)
            # This output is strictly advisory for workflow routing; never a provider grant.
            if source_stage!='premarket':
                return 'not_premarket'
        S.need(H._day(now)==day and H._day(verified)==day)
        if classify_only:
            return 'premarket'
        doc=_verified_control(raw,day,pin,created)
        return PreOrigin(run,control_sha,S.blob(raw),pin,day,target,doc['request_id'],verified,updated)
    except Exception:
        if diagnostic is not None:
            diagnostic.append(phase)
        return None


SIBLING_WORKFLOW = '.github/workflows/ordinary-eod-after-premarket.yml'
SIBLING_WORKFLOW_NAME = 'Ordinary EOD after Premarket'
SIBLING_JOB = 'catchup / collect'


def verify_completed_event(event,env,*,pin,now,read_control,request=H.request_github,
                           classify_only=False, diagnostic=None):
    """Authenticate a real hosted workflow_run: completed before touching Store.

    `event` is the runner-provided event object, never a user dispatch body.
    The runtime must check out and execute only its independently pinned
    default-branch code. The source run is then re-verified using the API.
    """
    try:
        expected_workflow=H.COMPUTE+'/'+SIBLING_WORKFLOW+'@refs/heads/main'
        S.need(S.oid(pin) and env.get('GITHUB_ACTIONS')=='true' and
               env.get('GITHUB_REPOSITORY')==H.COMPUTE and
               env.get('GITHUB_REPOSITORY_ID')==str(H.COMPUTE_ID) and
               env.get('GITHUB_SHA')==pin and env.get('GITHUB_REF')=='refs/heads/main' and
               env.get('GITHUB_EVENT_NAME')=='workflow_run' and
               env.get('GITHUB_RUN_ATTEMPT')=='1' and env.get('GITHUB_WORKFLOW_REF')==expected_workflow and
               type(event) is dict and event['action']=='completed')
        S.need(_identity(event['repository'],H.COMPUTE_ID,label_key='full_name',label=H.COMPUTE,fork=False))
        workflow,source=event['workflow'],event['workflow_run']
        S.need(any(_identity(workflow,CONTROL_WORKFLOW_ID,label_key='name',label=name)
                   for name in CONTROL_COMPLETION_NAMES) and
               workflow['path']==H.CALLER and type(source['workflow_id']) is int and
               source['workflow_id']==CONTROL_WORKFLOW_ID and type(source['id']) is int and
               type(source['run_attempt']) is int and source['run_attempt']==1 and
               source['event']=='push' and source['head_branch']==CONTROL_BRANCH and
               source['status']=='completed' and source['conclusion']=='success' and S.oid(source['head_sha']))
        for key in ('repository','head_repository'):
            S.need(_identity(source[key],H.COMPUTE_ID,label_key='full_name',label=H.COMPUTE,fork=False))
        for key in ('actor','triggering_actor'):
            S.need(_identity(source[key],OWNER_ID,label_key='login',label=OWNER_LOGIN))
        run=str(source['id'])
        S.need(type(env.get('GITHUB_RUN_ID')) is str and H.NUMBER.fullmatch(env['GITHUB_RUN_ID']) and
               run!=env['GITHUB_RUN_ID'])
        return verify_origin(run,source['head_sha'],pin,now=now,read_control=read_control,
                             request=request,classify_only=classify_only,
                             **({} if diagnostic is None else {'diagnostic': diagnostic}))
    except Exception:
        if diagnostic is not None:
            diagnostic.append('completed_event_identity')
        return None


def classify_completed_event(event,env,*,pin,now,read_control,request=H.request_github, diagnostic=None) -> str | None:
    return verify_completed_event(event,env,pin=pin,now=now,read_control=read_control,
                                  request=request,classify_only=True, diagnostic=diagnostic)


class SiblingVerifyPending(Exception):
    """The authenticated sender's exact Verify step is not visible as complete yet."""


def _sibling_receipt(run,pin,expected_workflow_id,now,request,*,origin_completed_at=None):
    proof,jobs=_run_and_jobs(run,request)
    S.need(type(expected_workflow_id) is int and expected_workflow_id>0 and
           type(proof['workflow_id']) is int and proof['workflow_id']==expected_workflow_id and
           proof['name']==SIBLING_WORKFLOW_NAME and proof['event']=='workflow_run' and
           proof['head_sha']==pin and proof['head_branch']=='main' and
           proof['path'] in (SIBLING_WORKFLOW,SIBLING_WORKFLOW+'@refs/heads/main') and
           (proof['status']=='in_progress' or
             (proof['status']=='completed' and proof['conclusion']=='success')))
    for key in ('repository','head_repository'):
        S.need(_identity(proof[key],H.COMPUTE_ID,label_key='full_name',label=H.COMPUTE,fork=False))
    refs=[ref for ref in proof['referenced_workflows'] if ref['path'].split('@',1)[0]==H.COMPUTE+'/'+H.CALLEE]
    S.need(len(refs)==1 and refs[0]['sha']==pin and refs[0]['ref']=='refs/heads/main')
    # A same-invocation sender can emit immediately after the real Verify
    # step, before GitHub marks the entire job/workflow completed.
    matching=[job for job in jobs if job.get('name')==SIBLING_JOB]
    S.need(len(matching)==1)
    job=matching[0]
    S.need(type(job['run_id']) is int and job['run_id']==int(run) and
           type(job['run_attempt']) is int and job['run_attempt']==1 and job['head_sha']==pin and
           (job['status']=='in_progress' or
             (job['status']=='completed' and job['conclusion']=='success')))
    created,began=(_utc_stamp(proof[k]) for k in ('created_at','run_started_at'))
    # Pending Verify is retryable only when the authenticated origin already finished.
    if origin_completed_at is not None:
        S.need(origin_completed_at<=created)
    steps=[step for step in job['steps'] if step.get('name')==H.VERIFY_STEP]
    if (proof['status']==job['status']=='in_progress' and len(steps)==1
            and type(steps[0].get('number')) is int and steps[0]['number']>0
            and steps[0].get('status')=='in_progress' and steps[0].get('conclusion') is None
            and steps[0].get('completed_at') is None):
        started=_utc_stamp(steps[0]['started_at'])
        S.need(created<=began<=_utc_stamp(job['started_at'])<=started<=now and
               H._day(created)==H._day(started)==H._day(now))
        raise SiblingVerifyPending()
    _,start,verified=_completed_step(job,H.VERIFY_STEP)
    S.need(created<=began<=_utc_stamp(job['started_at'])<=start<=verified<=now and
           H._day(created)==H._day(verified)==H._day(now))
    if job['status']=='completed':
        S.need(verified<=_utc_stamp(job['completed_at'])<=now)
    return created,verified


def verify_distinct_publication(repo,*,run,pin,publication_commit,workflow_id,now,
                                read_control,request=H.request_github,recheck_pending=None):
    """Accept only a real catch-up Verify over its own exact tagged ordinary write.

    Caller supplies the reviewed workflow ID and authenticated Store read
    capability. This never falls through to the v1 scheduled receiver and
    does not write, acquire, or prove that a supplier was called.
    """
    from scripts import private_writer_single_request as W
    from scripts import verify_store_publication as V
    try:
        S.need(S.oid(pin) and S.oid(publication_commit) and now.utcoffset() is not None and
               type(run) is str and H.NUMBER.fullmatch(run))
        day=H._day(now)
        head=H.tagged_main(repo)
        S.need(S.remote(repo,S.TAG+publication_commit)==publication_commit and
               S.val(repo,'cat-file','-t',publication_commit)=='commit')
        prefix=f'collector-state/{day[:7]}/{day}-previous_session_eod-'
        diagnostic=S.ROOT+prefix+S.sha((run+'-1').encode())[:16]+'-conflicts.json'
        raw=S.read(repo,publication_commit,diagnostic)
        S.need(type(raw) is bytes and 0<len(raw)<=4_000_000)
        diag=H._json(raw)
        marker=diag['ordinary_pre_origin']
        S.need(type(marker) is dict and type(marker.get('source_run_id')) is str and
               marker['source_run_id']!=run and S.oid(marker.get('control_sha')))
        original=verify_origin(marker['source_run_id'],marker['control_sha'],pin,now=now,
                               read_control=read_control,request=request)
        S.need(original is not None and marker==original.binding())
        try:
            created,verified=_sibling_receipt(run,pin,workflow_id,now,request,
                                              origin_completed_at=original.completed_at)
        except SiblingVerifyPending:
            if recheck_pending is None:
                raise
            next_now=recheck_pending()
            S.need(next_now>=now and H._day(next_now)==day)
            created,verified=_sibling_receipt(run,pin,workflow_id,next_now,request,
                                              origin_completed_at=original.completed_at)
        S.need(original.completed_at<=created<=verified)

        occ=W._request_ref(W._ORDINARY_ROUTE,day,'previous-session',frozenset({W._ORDINARY_ROUTE}))
        claim=S.remote(repo,occ)
        S.need(S.oid(claim))
        if S.git(repo,'cat-file','-e',claim+'^{commit}',allow_fail=True).returncode:
            from scripts.retained_price_only_dispatch import _fetch
            _fetch(repo,claim)
        S.need(S.val(repo,'cat-file','-t',claim)=='commit')
        exact_claim=dict(schema_version=1,identity=dict(route=W._ORDINARY_ROUTE,request_day=day,
                request_id='previous-session'),payload_sha=original.control_sha,run_id=run,
                ordinary_occurrence=dict(entrypoint='pre_sibling',target_session=original.target))
        S.need(S.read(repo,claim,'request.json')==S.encode(exact_claim))

        req=f'ordinary-pre-catchup-{day}-{original.source_run_id}'
        manifest=S.ROOT+prefix+S.sha(req.encode())[:16]+'-publication.json'
        manifest_raw=S.read(repo,publication_commit,manifest)
        S.need(type(manifest_raw) is bytes and 0<len(manifest_raw)<=4_000_000)
        m=H._json(manifest_raw)
        refs=V._verify_required_manifest(repo,publication_commit,manifest)
        S.need(m.get('request_id')==req and m.get('trade_date')==day and
               m.get('stage')=='previous_session_eod' and
               {'path':diagnostic,'blob_sha':S.blob(raw)} in refs)
        graph=S.val(repo,'rev-list','--parents','-n1',publication_commit).split()
        S.need(len(graph)==2 and graph[0]==publication_commit and diag.get('store_input_sha')==graph[1])
        changes=S.val(repo,'diff-tree','--no-commit-id','--no-renames','--name-status','-r',
                      graph[1],publication_commit,'--',manifest,diagnostic).splitlines()
        S.need(set(changes)=={f'A\t{manifest}',f'A\t{diagnostic}'} and len(changes)==2)
        invocation=dict(request_id=req,invocation_id=run+'-1',repository=H.COMPUTE,workflow=SIBLING_WORKFLOW_NAME,
                        run_id=run,run_attempt='1',event='workflow_run',mode='previous_session_eod')
        S.need(diag.get('schema_version')==1 and diag.get('diagnostic_authority')=='non_authoritative_conflict_evidence' and
               diag.get('trade_date')==day and diag.get('compute_sha')==pin and diag.get('invocation')==invocation and
               diag['ordinary_target_progress']['accounting_et_date']==day and
               diag['ordinary_target_progress']['target_eod_session']==original.target)
        publication=dict(status='durability_verified',store_commit_sha=publication_commit,
                         remote_main_sha=publication_commit,durability_ref=S.TAG+publication_commit,
                         verified_required_outputs=refs)
        binding=dict(primary_commit=publication_commit,store_head=head,publication=publication,run_id=run,
                     compute_commit=pin,accounting_day=day,manifest=manifest,
                     origin=original.binding(),request_id=req)
        S.need(H.same_publication_at_head(repo,binding,head) and S.remote(repo,occ)==claim)
        return binding
    except Exception:
        return None
