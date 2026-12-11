"""Distinct opaque PRE-sibling wire, reusing the existing private backup owner."""
from hmac import compare_digest
import os
from pathlib import Path
import stat
import sys
from time import sleep

from scripts import ordinary_eod_pre_catchup as C
from scripts import ordinary_eod_pre_origin as O
from scripts import ordinary_retained_handoff as H
from scripts import retained_price_only_slots as S

EVENT='ordinary-eod-pre-catchup-v2'
DOMAIN=b'ORDINARY-EOD-PRE-CATCHUP-HANDOFF-V2\0'
SIGNAL='ordinary-pre-catchup-opaque-signal-v2.json'


def payload(run,day,pin,commit):
    S.need(type(run) is str and H.NUMBER.fullmatch(run) and S.oid(pin) and S.oid(commit))
    return {'run':run,'commitment':S.sha(DOMAIN+S.encode([run,S.day(day),pin,commit]))}


def workflow_id(env):
    raw=env.get('ORDINARY_EOD_PRE_CATCHUP_WORKFLOW_ID','')
    S.need(type(raw) is str and H.NUMBER.fullmatch(raw))
    return int(raw)


def send_signal(value,token,*,request=H.request_github):
    try:
        S.need(H._valid(value))
        code,body=request('POST',f'/repos/{H.STORE}/dispatches',token=token,
                          payload={'event_type':EVENT,'client_payload':value})
        return code==204 and not body
    except Exception:
        return False


def bind_receiver(repo,value,pin,now,*,registered_workflow_id,read_control,request=H.request_github):
    try:
        S.need(H._valid(value) and S.oid(pin))
        day=H._day(now)
        head=H.tagged_main(repo)
        selected=next((commit for commit in H.bounded_line(repo,head) if compare_digest(
            payload(value['run'],day,pin,commit)['commitment'],value['commitment'])),None)
        S.need(S.oid(selected))
        result=O.verify_distinct_publication(repo,run=value['run'],pin=pin,publication_commit=selected,
                  workflow_id=registered_workflow_id,now=now,read_control=read_control,request=request)
        S.need(result is not None and result['store_head']==head)
        return result
    except Exception:
        return None


def receiver_dispatch(env):
    """Select v2 by the authenticated envelope, never by its client payload."""
    path=Path(env['GITHUB_EVENT_PATH'])
    with path.open('rb') as stream:
        raw=stream.read(65537)
    S.need(0<len(raw)<=65536)
    event=H._json(raw)['action']
    if event==H.EVENT:
        return (*H.runtime_event(env),None)
    S.need(event==EVENT and env.get('ORDINARY_RETAINED_PRE_CATCHUP_ENABLED')=='true')
    registered=workflow_id(env)
    return (*H.runtime_event(env,event_type=EVENT),registered)


def _sender(env):
    pin=env['GITHUB_SHA']
    now=H._clock()
    S.need(env.get('ORDINARY_EOD_PRE_CATCHUP_SIGNAL_ENABLED')=='true')
    registered=workflow_id(env)
    state=Path(env['RUNNER_TEMP'])
    marker=C.load_binding(state/C.STATE_FILE,env=env,pin=pin,now=now)
    return state,marker,registered,now


def _wait_for_sibling_verify_visibility():
    sleep(2)
    return H._clock()


def prepare(env):
    state,marker,registered,now=_sender(env)
    compute=Path(__file__).resolve().parents[1]
    pin=marker['compute_pin']
    S.need(S.val(compute,'rev-parse','HEAD')==pin)
    store=Path.cwd()
    commit=S.val(store,'rev-parse','HEAD')
    original=O.verify_distinct_publication(store,run=marker['run_id'],pin=pin,publication_commit=commit,
          workflow_id=registered,now=now,read_control=lambda sha,path:C._read_control(compute,sha,path),
          recheck_pending=_wait_for_sibling_verify_visibility)
    S.need(original is not None and original['origin']==marker['origin'])
    path=state/SIGNAL
    C.write_binding(path,payload(marker['run_id'],marker['accounting_day'],pin,commit))


def send(env,*,request=H.request_github):
    state,marker,_,_=_sender(env)
    path=state/SIGNAL
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as fp:
        info=os.fstat(fp.fileno())
        S.need(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1 and
               stat.S_IMODE(info.st_mode)==0o600 and 0<info.st_size<=200)
        value=S.parse(fp.read(201))
    S.need(H._valid(value) and value['run']==marker['run_id'])
    path.unlink()  # Unknown acknowledged or not: never resend.
    return send_signal(value,env['MARKET_DATA_STORE_TOKEN'],request=request)


def main(argv=None,env=None):
    args=sys.argv[1:] if argv is None else argv
    env=os.environ if env is None else env
    try:
        if args==['prepare']:
            prepare(env)
            return 0
        if args==['send']:
            return 0 if send(env) else 2
        if args==['receive']:
            compute,store,value,pin,registered=receiver_dispatch(env)
            S.need(registered is not None)
            S.need(bind_receiver(store,value,pin,H._clock(),registered_workflow_id=registered,
                      read_control=lambda sha,path:C._read_control(compute,sha,path)) is not None)
            return 0
    except Exception:
        pass
    return 2


if __name__=='__main__':
    raise SystemExit(main())
