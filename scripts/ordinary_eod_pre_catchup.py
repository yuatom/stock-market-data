"""Hosted-only bridge: trusted PRE completion, one Store claim, ordinary run."""
import os
from pathlib import Path
import stat
import subprocess
import sys

from scripts import ordinary_eod_pre_origin as O
from scripts.ordinary_eod_diagnostics import emit_hold
from scripts import retained_price_only_slots as S
from scripts import private_writer_single_request as W
from scripts.ordinary_store_snapshot import classify_gap_states, resolve_snapshot, snapshot_is_current
from scripts.ordinary_eod_schedule_admission import (
    daily_series_settlement_mature, daily_universe, load_collection_universe,
    load_yaml, ticker_effective_at, ordinary_final_gap_states, _run_received_at, scheduled_window_day,
)
from scripts.private_writer_single_request import reserve_ordinary_eod_occurrence
from scripts.reviewed_equity_calendar import previous_eligible_eod_session
from scripts.run_private_authority_route import STORE_URL

STATE_FILE='ordinary-pre-catchup-origin-v1.json'
CONTROL_URL='https://github.com/yuatom/stock-market-data.git'


def resolve(event,env,*,pin,now,read_control,request=O.H.request_github):
    origin=O.verify_completed_event(event,env,pin=pin,now=now,read_control=read_control,request=request)
    if origin is None:
        return None
    return dict(schema_version=1, accounting_day=origin.accounting_day, target_session=origin.target,
                compute_pin=pin, run_id=env['GITHUB_RUN_ID'], origin=origin.binding())


def write_binding(path,value):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as stream:
        stream.write(S.encode(value))


def load_binding(path,*,env,pin,now):
    S.need(env.get('GITHUB_ACTIONS')=='true' and env.get('GITHUB_EVENT_NAME')=='workflow_run' and
           env.get('GITHUB_REPOSITORY')==O.H.COMPUTE and env.get('GITHUB_REPOSITORY_ID')==str(O.H.COMPUTE_ID) and
           env.get('GITHUB_WORKFLOW_REF')==O.H.COMPUTE+'/'+O.SIBLING_WORKFLOW+'@refs/heads/main' and
           env.get('GITHUB_REF')=='refs/heads/main' and env.get('GITHUB_SHA')==pin and S.oid(pin) and
           env.get('GITHUB_RUN_ATTEMPT')=='1' and O.H.NUMBER.fullmatch(env.get('GITHUB_RUN_ID','')))
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
        info=os.fstat(stream.fileno())
        S.need(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1 and
               stat.S_IMODE(info.st_mode)==0o600 and 0<info.st_size<=8192)
        value=S.parse(stream.read(8193))
    S.need(set(value)=={'schema_version','accounting_day','target_session','compute_pin','run_id','origin'} and
           type(value['schema_version']) is int and value['schema_version']==1 and
           value['compute_pin']==pin and value['run_id']==env['GITHUB_RUN_ID'])
    day=O.H._day(now)
    S.need(value['accounting_day']==day and value['target_session']==previous_eligible_eod_session(day) and
           value['target_session'] is not None)
    origin=value['origin']
    S.need(set(origin)=={'kind','source_run_id','control_sha','control_blob_sha','verified_at','completed_at'} and
           origin['kind']=='verified_original_premarket_control_v1' and
           O.H.NUMBER.fullmatch(origin['source_run_id']) and origin['source_run_id']!=value['run_id'] and
           S.oid(origin['control_sha']) and S.oid(origin['control_blob_sha']))
    verified,completed=(O._utc_stamp(origin[k],provider=False) for k in ('verified_at','completed_at'))
    S.need(verified<=completed<=now and O.H._day(verified)==day)
    return value


def request_id(marker):
    return f"ordinary-pre-catchup-{marker['accounting_day']}-{marker['origin']['source_run_id']}"


def admit(*,store,base,marker,run_id,clock,universe,config,verify_origin,verify_schedule=None):
    try:
        day,target=marker['accounting_day'],marker['target_session']
        now=clock()
        S.need(S.oid(base) and O.H._day(now)==day and target==previous_eligible_eod_session(day) and
               target is not None and marker['run_id']==run_id and
               daily_series_settlement_mature(trade_date=day,config=config,now_et=now)[0])
        snapshot = resolve_snapshot(store,base)
        S.need(snapshot is not None)
        def current():
            return (O.H._day(clock())==day and verify_origin() is True and snapshot_is_current(store,snapshot))
        S.need(current())
        gap=classify_gap_states(ordinary_final_gap_states(store,snapshot.data_commit,target,universe=universe))
        if gap!='needs_data':
            return gap if current() else 'held'
        result = reserve_ordinary_eod_occurrence(store,source='pre_sibling',accounting_day=day,
            payload_sha=marker['origin']['control_sha'],run_id=run_id,run_attempt='1',clock=clock,authority=current)
        if result != 'existing' or verify_schedule is None:
            return result
        ref = W._request_ref(W._ORDINARY_ROUTE,day,'previous-session',frozenset({W._ORDINARY_ROUTE}))
        expiry = S.remote(store,ref)
        S.need(S.oid(expiry) and current())
        if S.git(store,'cat-file','-t',expiry,allow_fail=True).returncode != 0:
            S.git(store,'fetch','--quiet','--no-tags','--no-write-fetch-head','origin',expiry)
        _, raw_exit = W.read_ordinary_expiry_record(store,expiry)
        exit_record = S.parse(raw_exit)
        original = exit_record['original_claim']
        S.need(S.oid(original))
        original_run = S.parse(S.read(store,original,'request.json'))
        previous_run = original_run['run_id']
        previous_pin = original_run['payload_sha']
        S.need(previous_pin==marker['compute_pin'])
        checked = S.stamp(exit_record['checked_at_utc'])
        return W.take_expired_ordinary_claim(store,expiry,accounting_day=day,
            previous_run_id=previous_run,previous_payload_sha=previous_pin,new_run_id=run_id,
            new_payload_sha=marker['origin']['control_sha'],now=clock(),
            verify_original=lambda:verify_schedule(previous_run,previous_pin,checked),authority=current)
    except Exception:
        return 'held'


def publish(store,base,candidate,marker,relative_manifest,*,before_push):
    """Publish a single known ordinary child and its retention tag atomically."""
    from scripts import private_writer_single_request as W
    from scripts import push_proof_store_commit as B
    from scripts import verify_store_publication as V
    try:
        day=marker['accounting_day']
        run=marker['run_id']
        identity=marker['origin']
        req=request_id(marker)
        prefix=f'collector-state/{day[:7]}/{day}-previous_session_eod-'
        S.need(relative_manifest==prefix+S.sha(req.encode())[:16]+'-publication.json')
        manifest=S.ROOT+relative_manifest
        diag_path=S.ROOT+prefix+S.sha((run+'-1').encode())[:16]+'-conflicts.json'
        S.need(S.oid(base) and S.oid(candidate) and
               S.val(store,'rev-list','--parents','-n1',candidate).split()==[candidate,base] and
               S.val(store,'rev-parse','HEAD')==candidate and not S.val(store,'status','--porcelain'))
        S.need(S.read(store,base,manifest) is None and S.read(store,base,diag_path) is None)
        B.verify_exact_output_closure(store,base,candidate,manifest)
        raw=S.read(store,candidate,diag_path)
        diag=O.H._json(raw)
        S.need(diag['ordinary_pre_origin']==identity and diag['compute_sha']==marker['compute_pin'] and
               diag['store_input_sha']==base and diag['trade_date']==day and
               diag['invocation']['request_id']==req and diag['invocation']['invocation_id']==run+'-1' and
               diag['invocation']['event']=='workflow_run' and
               diag['ordinary_target_progress']['target_eod_session']==marker['target_session'])
        occ=W._request_ref(W._ORDINARY_ROUTE,day,'previous-session',frozenset({W._ORDINARY_ROUTE}))
        claim=S.remote(store,occ)
        S.need(S.oid(claim) and S.read(store,claim,'request.json')==S.encode(dict(schema_version=1,
            identity=dict(route=W._ORDINARY_ROUTE,request_day=day,request_id='previous-session'),
            payload_sha=identity['control_sha'],run_id=run,
            ordinary_occurrence=dict(entrypoint='pre_sibling',target_session=marker['target_session']))))
        refs={S.MAIN:candidate,S.TAG+candidate:candidate}
        snapshot=resolve_snapshot(store,base)
        S.need(snapshot is not None)
        def current():
            return before_push() is True and snapshot_is_current(store,snapshot) and S.remote(store,occ)==claim
        S._push_expected_ref_set(store,base,refs,current)
        V._verify_required_manifest(store,candidate,manifest)
        return all(S.remote(store,ref)==sha for ref,sha in refs.items())
    except Exception:
        return False


def _read_control(compute,sha,path):
    S.need(S.oid(sha) and path==O.CONTROL_FILE)
    if S.git(compute,'cat-file','-t',sha,allow_fail=True).returncode!=0:
        # Read the authenticated object's bytes only, never checkout, hooks,
        # artifacts, caches, tags, or any branch from the original workflow.
        env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_SYSTEM='/dev/null',GIT_CONFIG_GLOBAL='/dev/null',
                   GIT_TERMINAL_PROMPT='0',GIT_NO_REPLACE_OBJECTS='1')
        S.git(compute,'-c','protocol.allow=never','-c','protocol.https.allow=always','fetch','--quiet',
              '--no-tags','--no-write-fetch-head',CONTROL_URL,sha,env=env)
    return O.read_exact_control(compute,sha,path)


def main(argv=None):
    args=sys.argv[1:] if argv is None else argv
    phase = 'classify_setup'
    try:
        S.need(len(args)==1 and args[0] in ('classify','resolve','claim','check','publish'))
        compute=Path(__file__).resolve().parents[1]
        pin=os.environ['GITHUB_SHA']
        S.need(S.val(compute,'rev-parse','HEAD')==pin)
        state=Path(os.environ['RUNNER_TEMP'])/STATE_FILE
        if args[0] in ('classify','resolve'):
            phase = 'classify_event_read'
            with open(os.environ['GITHUB_EVENT_PATH'],'rb') as fp:
                raw=fp.read(131073)
            S.need(0<len(raw)<=131072)
            event=O.H._json(raw)
            reader=lambda sha,path:_read_control(compute,sha,path)
            if args[0]=='classify':
                phase = 'classify_event_origin'
                diagnostic = []
                result=O.classify_completed_event(event,os.environ,pin=pin,now=O.H._clock(),
                                                 read_control=reader, diagnostic=diagnostic)
                if diagnostic:
                    phase = diagnostic[0]
                S.need(result in ('premarket','not_premarket'))
                phase = 'classify_output'
                with open(os.environ['GITHUB_OUTPUT'],'a',encoding='utf-8') as out:
                    out.write('classification='+result+'\n')
                return 0
            marker=resolve(event,os.environ,pin=pin,now=O.H._clock(),read_control=reader)
            S.need(marker is not None)
            write_binding(state,marker)
            return 0
        marker=load_binding(state,env=os.environ,pin=pin,now=O.H._clock())
        S.need(os.environ['TRADE_DATE']==marker['accounting_day'])
        if args[0]=='check':
            return 0
        root=Path.cwd()
        base=(state.parent/'market-data-store-input-sha').read_text().strip()
        if args[0]=='publish':
            def authority():
                return (load_binding(state,env=os.environ,pin=pin,now=O.H._clock())==marker and
                        S.val(root,'remote','get-url','--all','origin')==STORE_URL and
                        S.val(root,'remote','get-url','--push','--all','origin')==STORE_URL)
            return 0 if publish(root,base,S.val(root,'rev-parse','HEAD'),marker,
                                os.environ['PUBLICATION_MANIFEST_PATH'],before_push=authority) else 2
        config=load_yaml(compute/'config/market-data-store.yaml')
        universe=load_collection_universe(compute/'config/collection-universe.json')
        entries={symbol:(asset,ticker_effective_at(universe,symbol)) for symbol,asset in daily_universe(universe)
                 if symbol!='SOXX'}
        def exact_origin():
            return (S.val(root,'rev-parse','HEAD')==base and S.val(root,'remote','get-url','--all','origin')==STORE_URL and
                    S.val(root,'remote','get-url','--push','--all','origin')==STORE_URL)
        def exact_schedule(run, source_pin, expiry_at):
            S.need(O.H.NUMBER.fullmatch(run) and source_pin==pin)
            received = _run_received_at(run,source_pin,O.H.request_github)
            return scheduled_window_day(received)==marker['accounting_day'] and received<=expiry_at
        result=admit(store=root,base=base,marker=marker,run_id=os.environ['GITHUB_RUN_ID'],clock=O.H._clock,
                     universe=entries,config=config,verify_origin=exact_origin,verify_schedule=exact_schedule)
        if result=='already_qualified':
            (state.parent/'ordinary-eod-already-qualified').write_text('true\n')
            return 0
        return 0 if result=='reserved' else 2
    except Exception:
        if args == ['classify']:
            emit_hold('pre_catchup', phase, env=os.environ)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
