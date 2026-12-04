"""Provider-free hosted executor for an approved, source-bound suffix replay."""
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import re

import yaml

from scripts import ordinary_eod_pre_origin as O
from scripts import private_writer_single_request as once
from scripts import push_proof_store_commit as publish
from scripts import reconcile_retained_daily as existing
from scripts import retained_daily_suffix_authority as A
from scripts import retained_daily_suffix_core as C
from scripts import retained_daily_suffix_hydrate as H
from scripts import retained_daily_suffix_replay as replay
from scripts import retained_price_only_slots as S
from scripts import verify_store_publication as verify
from scripts.run_daily_basis_route import GitHubAPI

RECEIPT='reconciliation-authority/native-daily-suffix.json'
RECEIPTS='refs/heads/reconciliation-receipts/native-daily-suffix/'
COMPUTE='yuatom/stock-market-data'
STORE='yuatom/stock-market-data-store'
PHASES=frozenset({'EVENT_INPUT','COMPUTE_ORIGIN','STORE_ORIGIN','STORE_IDENTITY','HOSTED_RUN',
                  'COMPUTE_PIN','STORE_BASE','PRIVATE_RECEIPT','ORIGINAL_EVIDENCE','TARGET_PREIMAGE',
                  'REPLAY_CANDIDATE','CANDIDATE_CLOSURE','WRITE_RESERVATION','EXACT_STORE_WRITE','DURABLE_READBACK'})
ORIGIN_FAILURE_CODES=frozenset({'RETAINED_GIT_ROUTING_INVALID','RETAINED_ORIGIN_INVALID',
                               'RETAINED_GIT_HOOK_INVALID','RETAINED_GIT_FAILED','RETAINED_GIT_UNAVAILABLE'})



def public_inputs(env):
    path=Path(env['GITHUB_EVENT_PATH'])
    with path.open('rb') as stream:
        raw=stream.read(262145)
    A.need(0<len(raw)<=262144)
    event=existing.strict_json(raw)
    inputs=event['inputs']
    A.need(type(inputs) is dict and set(inputs)=={'operation','request_json','expected_compute_sha'} and
           inputs['operation']==A.OPERATION and S.oid(inputs['expected_compute_sha']) and
           type(inputs['request_json']) is str and 0<len(inputs['request_json'].encode())<=192 and
           event.get('ref') in {'main','refs/heads/main'})
    scope=existing.strict_json(inputs['request_json'])
    A.need(type(scope) is dict and set(scope)=={'kind','commitment'} and scope['kind']==A.KIND and A.token(scope['commitment']))
    return inputs['expected_compute_sha'],scope['commitment']


def receipt_at(store, compute, base, commitment, now):
    ref=f'{RECEIPTS}{compute}/{commitment}'
    receipt=H.read_ref(store,ref)
    A.need(S.oid(receipt) and H.exact_commit(store,receipt)==[base])
    raw=S.read(store,receipt,RECEIPT)
    doc=A.bound_scope(raw,commitment,compute=compute,current_store=base,current_time=now)
    A.need(S.git(store,'diff-tree','-z','-r','--no-renames','--name-status',base,receipt).stdout==
           b'A\0'+RECEIPT.encode()+b'\0' and H.read_ref(store,ref)==receipt)
    return ref,receipt,raw,doc


def current():
    return datetime.now(timezone.utc)


def execute(compute,store,env, *, phase=lambda name: None):
    phase('EVENT_INPUT')
    pin,commitment=public_inputs(env)
    phase('COMPUTE_ORIGIN')
    existing._require_origin(compute,COMPUTE)
    phase('STORE_ORIGIN')
    existing._require_origin(store,STORE)
    phase('STORE_IDENTITY')
    token=env['MARKET_DATA_STORE_TOKEN']
    info=GitHubAPI(token).request('GET','/repos/'+STORE)
    A.need(info.get('id')==A.STORE_ID and info.get('private') is True and info.get('full_name')==STORE and
           info.get('default_branch')=='main' and info.get('owner',{}).get('login')==A.OWNER[0])
    phase('HOSTED_RUN')
    rid=env.get('GITHUB_RUN_ID','')
    A.need(isinstance(rid,str) and re.fullmatch('[1-9][0-9]{0,19}',rid))
    get=H.get_metadata
    run=O._get(f'/repos/{COMPUTE}/actions/runs/{rid}/attempts/1',get)
    A.runner_scope(env,run,S.remote(compute,S.MAIN),pin)
    phase('COMPUTE_PIN')
    A.need(S.val(compute,'rev-parse','HEAD')==pin and not S.val(compute,'status','--porcelain','--untracked-files=all'))
    phase('STORE_BASE')
    base=O.H.tagged_main(store)
    A.need(S.val(store,'rev-parse','HEAD')==base and not S.val(store,'status','--porcelain','--untracked-files=all'))
    phase('PRIVATE_RECEIPT')
    ref,receipt,raw,doc=receipt_at(store,pin,base,commitment,current())
    targets=doc['targets']
    scope=doc['source']|{'symbols':[x['symbol'] for x in targets]}
    phase('ORIGINAL_EVIDENCE')
    data,original_authority=H.hydrate(compute,store,scope,request=get)
    phase('TARGET_PREIMAGE')
    config=yaml.safe_load((compute/'config/market-data-store.yaml').read_text(encoding='utf-8'))
    profiles=config['collector']['twelve_data_daily']['historical_revision_identity_profiles']
    market=store/S.ROOT
    symbol_scopes={}
    for target in targets:
        symbol=target['symbol']
        path=C.index_relative(symbol)
        index=S.read(store,base,S.ROOT+path.as_posix())
        A.need(type(index) is bytes and 0<len(index)<=131072 and S.blob(index)==target['index_blob'])
        identity=existing.strict_json(index)
        symbol_scopes[symbol]=C.Scope(symbol,identity['asset_class'],identity['identity_effective_from'],
                                      tuple(target['dates']),target['index_blob'])
    replay_id='native-suffix-'+commitment
    phase('REPLAY_CANDIDATE')
    result,manifest,outputs=replay.prepare_and_stage(market,receipt_id=replay_id,origin_scope=scope,
                authenticated_origin=data,acquired_receipt=original_authority,symbol_scopes=symbol_scopes,
                production_profiles=profiles)
    if manifest is None:
        A.need(not S.val(store,'status','--porcelain','--untracked-files=all'))
        return dict(status='already_present',rows_added=0)
    manifest_path,body=manifest
    with (market/manifest_path).open('xb') as f:
        f.write(body)
    S.git(store,'add','--',*(S.ROOT+p for p in (*outputs,manifest_path)))
    S.git(store,'-c','commit.gpgsign=false','commit','--quiet','-m','data: append verified retained daily rows')
    candidate=S.val(store,'rev-parse','HEAD')
    phase('CANDIDATE_CLOSURE')
    full=C.validate_publication(store,base,candidate,scope['accounting_day'],replay_id,list(result),outputs)

    def authorized():
        A.need(S.remote(compute,S.MAIN)==pin and S.remote(store,S.MAIN)==base and
               S.remote(store,S.TAG+base)==base and H.read_ref(store,ref)==receipt)
        A.bound_scope(raw,commitment,compute=pin,current_store=base,current_time=current())
        return True

    phase('WRITE_RESERVATION')
    accounting=current().astimezone(A.ET).date().isoformat()
    claim=once.reserve(store,route='maintenance-requests',request_day=accounting,
               request_id=replay_id,payload_sha=receipt,run_id=rid,authority=authorized)
    A.need(claim=='reserved' and authorized())

    def verified_git(*args):
        if args[0]=='push':
            A.need(authorized())
        return publish.git_command(store,*args)

    phase('EXACT_STORE_WRITE')
    pushed=publish.push_exact(store,base,candidate,attempts=1,run=verified_git)
    A.need(pushed['remote_main_sha']==candidate and pushed['push_attempts']==1)
    phase('DURABLE_READBACK')
    published=verify.verify_publication(store,candidate,required_manifest=full)
    A.need(published['status']=='durability_verified')
    C.validate_publication(store,base,candidate,scope['accounting_day'],replay_id,list(result),outputs)
    return dict(status='verified',rows_added=sum(map(len,result.values())))


def main():
    seen='ENTRYPOINT'
    def progress(name):
        nonlocal seen
        seen=name if name in PHASES else 'ENTRYPOINT'
    try:
        result=execute(Path.cwd(),Path('../store').resolve(),os.environ,phase=progress)
    except Exception as exc:
        # Finite labels only. Never echo an exception, input, paths or credentials.
        result=dict(status='RETAINED_NATIVE_SUFFIX_UNCONFIRMED',phase=seen)
        if seen in ('COMPUTE_ORIGIN','STORE_ORIGIN') and type(exc) is existing.ReconciliationError:
            reason=str(exc)
            if reason in ORIGIN_FAILURE_CODES:
                result['reason']=reason
        print(json.dumps(result,sort_keys=True))
        return 1
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
