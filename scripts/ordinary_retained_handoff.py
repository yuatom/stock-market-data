"""Opaque ordinary-EOD sender and a private, read-only authenticated receiver."""
from contextlib import closing
from datetime import datetime, time, timezone
from http.client import HTTPSConnection
import hmac
import json
import os
from pathlib import Path
import re
import stat
import sys
from zoneinfo import ZoneInfo

from scripts.ordinary_schedule_clock import LEGACY_ORDINARY_CRON, is_ordinary_cron

from scripts import private_eodhd_fallback_intake as Intake
from scripts import retained_price_only_slots as S
from scripts import verify_store_publication as V
from scripts.reviewed_equity_calendar import previous_eligible_eod_session

COMPUTE='yuatom/stock-market-data'
COMPUTE_ID=1335059162
STORE='yuatom/stock-market-data-store'
STORE_ID=1335101677
CALLER='.github/workflows/market-data-collector.yml'
CALLEE='.github/workflows/market-data-collector-runtime.yml'
RECEIVER='.github/workflows/ordinary-retained-close.yml'
VERIFY_STEP='Verify durable Store publication'
EVENT='ordinary-eod-durable-v1'
SCHEDULE=LEGACY_ORDINARY_CRON
DOMAIN=b'ORDINARY-EOD-DURABLE-HANDOFF-V1\0'
WINDOW=ZoneInfo('America/New_York')
SIGNAL='ordinary-retained-opaque-signal.json'
NUMBER=re.compile(r'[1-9][0-9]{0,19}')


def _unique(pairs):
    result={}
    for key,value in pairs:
        S.need(key not in result)
        result[key]=value
    return result


def _json(raw):
    return json.loads(raw,object_pairs_hook=_unique)


def _clock():
    return datetime.now(timezone.utc)


def _day(now):
    local=now.astimezone(WINDOW)
    S.need(time(7,5)<=local.time()<time(9,30))
    return local.date().isoformat()


def payload(run,accounting_day,compute,commit):
    S.need(type(run) is str and NUMBER.fullmatch(run) and S.oid(compute) and S.oid(commit))
    return {'run':run,'commitment':S.sha(DOMAIN+S.encode([run,S.day(accounting_day),compute,commit]))}


def _valid(value):
    return (type(value) is dict and set(value)=={'run','commitment'} and
            type(value['run']) is str and NUMBER.fullmatch(value['run']) and
            type(value['commitment']) is str and re.fullmatch(r'[0-9a-f]{64}',value['commitment']))


def request_github(method,path,*,token=None,payload=None):
    headers={'Accept':'application/vnd.github+json','User-Agent':'ordinary-retained-close',
             'X-GitHub-Api-Version':'2026-03-10'}
    data=None
    if method=='POST':
        S.need(path==f'/repos/{STORE}/dispatches' and
               type(token) is str and re.fullmatch(r'[A-Za-z0-9_.-]{8,4096}',token))
        headers.update(Authorization='Bearer '+token,**{'Content-Type':'application/json'})
        data=S.encode(payload)
    else:
        S.need(method=='GET' and token is None and payload is None and re.fullmatch(
            r'/repos/'+re.escape(COMPUTE)+r'/actions/runs/[1-9][0-9]{0,19}/attempts/1(?:/jobs[?]per_page=30)?',path))
    with closing(HTTPSConnection('api.github.com',timeout=10)) as con:
        con.request(method,path,body=data,headers=headers)
        reply=con.getresponse()
        data=reply.read(1024*1024+1)
        S.need(len(data)<=1024*1024)
        return reply.status,data


def send_signal(value,token,*,request=request_github):
    try:
        S.need(_valid(value))
        status,raw=request('POST',f'/repos/{STORE}/dispatches',token=token,
                           payload={'event_type':EVENT,'client_payload':value})
        return status==204 and not raw
    except Exception:
        return False  # An uncertain dispatch is never retried.


def verify_public_run(run,compute,now,*,request=request_github):
    try:
        S.need(type(run) is str and NUMBER.fullmatch(run) and S.oid(compute))
        path=f'/repos/{COMPUTE}/actions/runs/{run}/attempts/1'
        status,raw=request('GET',path)
        S.need(status==200)
        doc=_json(raw)
        S.need(doc['id']==int(run) and doc['run_attempt']==1 and doc['event']=='schedule' and
               doc['head_branch']=='main' and doc['head_sha']==compute and
               doc['path'] in (CALLER,CALLER+'@main',CALLER+'@refs/heads/main') and
               doc['repository']['id']==COMPUTE_ID and doc['repository']['full_name']==COMPUTE)
        refs=[ref for ref in doc['referenced_workflows'] if ref['path'].split('@',1)[0]==COMPUTE+'/'+CALLEE]
        S.need(len(refs)==1 and refs[0]['sha']==compute)
        status,raw=request('GET',path+'/jobs?per_page=30')
        S.need(status==200)
        doc=_json(raw)
        jobs=doc['jobs'];S.need(type(jobs) is list and doc['total_count']==len(jobs) and 1<=len(jobs)<=30)
        matches=[step for job in jobs if job.get('head_sha')==compute and job.get('run_id')==int(run)
                 for step in (job.get('steps') or []) if step.get('name')==VERIFY_STEP]
        S.need(len(matches)==1)
        step=matches[0]
        at=datetime.fromisoformat(step['completed_at'].replace('Z','+00:00'))
        return (step['conclusion']=='success' and step['status']=='completed' and
                at<=now and _day(at)==_day(now))
    except Exception:
        return False


MAX_SHARED_HEAD_ADVANCES=12


def tagged_main(repo):
    head=S.remote(repo,S.MAIN)
    S.need(S.oid(head) and S.remote(repo,S.TAG+head)==head)
    if S.git(repo,'cat-file','-e',head+'^{commit}',allow_fail=True).returncode:
        from scripts.retained_price_only_dispatch import _fetch
        _fetch(repo,head)
    S.need(S.val(repo,'cat-file','-t',head)=='commit')
    return head


def bounded_line(repo,head):
    # Yield exact reachable candidates; merging or beyond the budget HOLDs.
    for _ in range(MAX_SHARED_HEAD_ADVANCES+1):
        yield head
        graph=S.val(repo,'rev-list','--parents','-n1',head).split()
        if len(graph)!=2 or graph[0]!=head or not S.oid(graph[1]):
            return
        head=graph[1]


def unchanged_linear_paths(repo,original,head,paths):
    protected=tuple(':(literal)'+p for p in paths)
    above=None
    for commit in bounded_line(repo,head):
        if above is not None and S.git(repo,'diff-tree','--quiet','-r',commit,above,'--',*protected,
                                       allow_fail=True).returncode!=0:
            return False
        if commit==original:
            return True
        above=commit
    return False


def publication_paths(binding):
    return (binding['manifest'],*(r['path'] for r in binding['publication']['verified_required_outputs']))


def same_publication_at_head(repo,binding,head,paths=()):
    original=binding['primary_commit']
    return (S.remote(repo,S.TAG+original)==original and (head==original or S.remote(repo,S.TAG+head)==head)
            and unchanged_linear_paths(repo,original,head,(*publication_paths(binding),*paths))
            and S.remote(repo,S.MAIN)==head)


def bind_receiver(repo,value,reviewed_compute,now,*,verify_run=verify_public_run):
    """Real Git readback consumes no authority from the incoming dispatch."""
    try:
        S.need(_valid(value) and S.oid(reviewed_compute))
        day=_day(now);target=previous_eligible_eod_session(day);S.need(target is not None)
        head=tagged_main(repo)
        commit=next((candidate for candidate in bounded_line(repo,head) if hmac.compare_digest(
            value['commitment'],payload(value['run'],day,reviewed_compute,candidate)['commitment'])),None)
        S.need(S.oid(commit) and S.remote(repo,S.TAG+commit)==commit)
        normal=f'scheduled-{day}-previous_session_eod'
        manifest=S.ROOT+f'collector-state/{day[:7]}/{day}-previous_session_eod-'+S.sha(normal.encode())[:16]+'-publication.json'
        public_proof=dict(status='durability_verified',store_commit_sha=commit,remote_main_sha=commit,
                          durability_ref=S.TAG+commit,verified_required_outputs=V._verify_required_manifest(repo,commit,manifest))
        S.need(Intake._same_ordinary_publication(repo,commit,day,target,public_proof,value['run'],reviewed_compute))
        S.need(verify_run(value['run'],reviewed_compute,now))
        binding=dict(primary_commit=commit,store_head=head,publication=public_proof,run_id=value['run'],
                     compute_commit=reviewed_compute,accounting_day=day,manifest=manifest)
        S.need(same_publication_at_head(repo,binding,head))
        return binding
    except Exception:
        return None


def _sender_identity(env):
    return (env.get('ORDINARY_RETAINED_HANDOFF_ENABLED')=='true' and env.get('SCHEDULED_ORDINARY_EOD')=='true'
            and env.get('GITHUB_ACTIONS')=='true' and env.get('GITHUB_REPOSITORY')==COMPUTE
            and env.get('GITHUB_EVENT_NAME')=='schedule' and env.get('GITHUB_REF')=='refs/heads/main'
            and is_ordinary_cron(env.get('BACKUP_EVENT_SCHEDULE')) and env.get('GITHUB_RUN_ATTEMPT')=='1'
            and env.get('GITHUB_WORKFLOW_REF')==COMPUTE+'/'+CALLER+'@refs/heads/main')


def _prepare(env):
    raw=sys.stdin.buffer.read(131073);S.need(0<len(raw)<=131072)
    value=_json(raw);commit=value['store_commit_sha'];pin=env['COMPUTE_SHA']
    S.need(value['status']=='durability_verified' and value['remote_main_sha']==commit and
           value['durability_ref']==S.TAG+commit and value['verified_required_outputs'] and
           env['TRADE_DATE']==_day(_clock()) and pin==env['GITHUB_SHA'])
    dest=Path(env['RUNNER_TEMP'])/SIGNAL
    # Existing quiet writer completed validation. No private ref leaves its memory.
    descriptor=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(descriptor,'wb') as out:
        out.write(S.encode(payload(env['GITHUB_RUN_ID'],env['TRADE_DATE'],pin,commit)))


def _send(env):
    path=Path(env['RUNNER_TEMP'])/SIGNAL
    descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(descriptor,'rb') as src:
        info=os.fstat(src.fileno())
        S.need(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and not info.st_mode & 0o077
               and info.st_nlink==1 and 0<info.st_size<=200)
        value=S.parse(src.read(201))
    S.need(value['run']==env['GITHUB_RUN_ID'])
    path.unlink()  # single scheduled action; failures/unknown are not resent.
    return send_signal(value,env['MARKET_DATA_STORE_TOKEN'])


def runtime_event(env, *, event_type=EVENT):
    S.need(env.get('ORDINARY_RETAINED_RECEIVER_ENABLED')=='true')
    event=Path(env['GITHUB_EVENT_PATH'])
    S.need(event.stat().st_size<=65536)
    doc=_json(event.read_bytes())
    repo=doc['repository'];sender=env['ORDINARY_RETAINED_SIGNAL_ACTOR_ID']
    S.need(env['GITHUB_ACTIONS']=='true' and env['GITHUB_REPOSITORY']==STORE and
           env['GITHUB_EVENT_NAME']=='repository_dispatch' and env['GITHUB_REF']=='refs/heads/main' and
           env['GITHUB_RUN_ATTEMPT']=='1' and env['GITHUB_WORKFLOW_REF']==STORE+'/'+RECEIVER+'@refs/heads/main'
           and doc['action']==event_type and repo['id']==STORE_ID and repo['full_name']==STORE and repo['private'] is True
           and NUMBER.fullmatch(sender) and doc['sender']['id']==int(sender))
    store=Path.cwd()
    compute=Path(__file__).resolve().parents[1]
    pin=env['REVIEWED_COMPUTE_SHA']
    S.need(S.val(compute,'rev-parse','HEAD')==pin and S.val(store,'rev-parse','HEAD')==env['GITHUB_SHA'])
    return compute,store,doc['client_payload'],pin


def _receive(env):
    if env.get('ORDINARY_RETAINED_RECEIVER_ENABLED')!='true':
        return 'inactive'
    compute, store, payload, pin=runtime_event(env)
    valid=bind_receiver(store,payload,pin,_clock())
    return 'bound_read_only' if valid is not None else 'held'


def main(argv=None):
    args=sys.argv[1:] if argv is None else argv
    state='held'
    try:
        if args==['receive']:
            state=_receive(os.environ)
        elif args in (['prepare'],['send']):
            if not _sender_identity(os.environ):
                return 0
            if args==['prepare']:
                _prepare(os.environ)
                return 0
            state='signal_sent' if _send(os.environ) else 'unconfirmed_no_retry'
    except Exception:
        state='held'
    print('ordinary_retained_handoff_'+state)
    return 2 if args==['receive'] and state=='held' else 0


if __name__=='__main__':
    raise SystemExit(main())
