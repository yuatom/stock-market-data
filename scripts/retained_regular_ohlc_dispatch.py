"""Default-off historical OHLC subtype of the existing retained reconciler."""
from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from scripts import private_writer_single_request as once
from scripts import reconcile_retained_soxx_dispatch as LEGACY
from scripts import retained_price_only_dispatch as shared
from scripts import retained_price_only_slots as S
from scripts import retained_regular_ohlc_admission as A
from scripts import retained_regular_ohlc_storage as G
from scripts.run_daily_basis_route import GitHubAPI

OPERATION='historical_regular_ohlc'
REQUEST_KIND='historical_regular_ohlc_recovery_v1'
RECEIPT='reconciliation-authority/historical-regular-ohlc-dispatch.json'
RECEIPT_PREFIX='refs/heads/reconciliation-receipts/historical-regular-ohlc/'
STAGE_PREFIX='refs/heads/reconciliation-staged/historical-regular-ohlc/'
PERMIT_PREFIX='refs/heads/reconciliation-owner-permits/historical-regular-ohlc/'
DOMAIN=b'RETAINED-HISTORICAL-REGULAR-OHLC-DISPATCH-V1\0'
STORE_ID=1335101677
_ONCE='maintenance-requests'


def need(ok):
    if not ok:
        raise ValueError('HISTORICAL_REGULAR_OHLC_AUTHORITY_HOLD')


def public_request(env):
    # Do not pass request bytes to a shell argv, GitHub workflow output or env
    # interpolation. Operator input may be invalid; only exact public pins leave here.
    need(env.get('HISTORICAL_OHLC_OWNER_ROUTE_ENABLED')=='true')
    path=Path(env['GITHUB_EVENT_PATH'])
    need(0<path.stat().st_size<=262144)
    with path.open('rb') as stream:
        raw=stream.read(262145)
    need(0<len(raw)<=262144)
    args=LEGACY._strict_json(raw)['inputs']
    need(set(args)=={'operation','expected_compute_sha','request_json'} and args['operation']==OPERATION)
    supplied=args['request_json'].encode('utf-8')
    need(0<len(supplied)<=192)
    value=LEGACY._strict_json(supplied)
    need(type(value) is dict and set(value)=={'kind','commitment'} and value['kind']==REQUEST_KIND)
    return LEGACY.public_request(env|{'EXPECTED_COMPUTE_SHA':args['expected_compute_sha'],
        'REQUEST_JSON':json.dumps(value|{'kind':'soxx_web_appendix_recovery_v1'})})


def private_identity(token):
    info=GitHubAPI(token).request('GET','/repos/'+LEGACY.STORE)
    need(info.get('id')==STORE_ID and info.get('private') is True and info.get('full_name')==LEGACY.STORE
         and info.get('default_branch')=='main' and info.get('owner',{}).get('login')=='yuatom')


def bound_receipt(raw,sha,commitment):
    need(type(raw) is bytes and 0<len(raw)<=16000 and
         hmac.compare_digest(S.sha(DOMAIN+raw),commitment))
    doc=S.parse(raw)
    fields={'schema_version','kind','compute_sha','workflow_ref','store_repository_id',
            'store_base','trade_date','symbol','valid_from','valid_until','salt','source','staging','approval'}
    need(type(doc) is dict and set(doc) in (fields,fields|{'store_transition'}) and
        type(doc['schema_version']) is int and doc['schema_version']==1 and doc['kind']==REQUEST_KIND and
        doc['compute_sha']==sha and doc['workflow_ref']==LEGACY.WORKFLOW_REF and
        type(doc['store_repository_id']) is int and doc['store_repository_id']==STORE_ID and
        S.oid(doc['store_base']) and doc['trade_date']==G.DAY and doc['symbol'] in G.MICS and
        type(doc['salt']) is str and re.fullmatch(r'[0-9a-f]{64}',doc['salt']) and doc['salt']!='0'*64)
    window=LEGACY._receipt_window(doc)
    source,staging,permit=(doc[k] for k in ('source','staging','approval'))
    need(type(source) is dict and set(source)=={'ref','commit','raw_blob','proof_blob'} and
         type(source['ref']) is str and re.fullmatch(re.escape(A.ARCHIVE_PREFIX)+r'[0-9a-f]{64}',source['ref']) and
         type(staging) is dict and set(staging)=={'base','commit'} and
         type(permit) is dict and set(permit)=={'commit','payload_blob','signature_blob'} and
         all(S.oid(v) for v in (source['commit'],source['raw_blob'],source['proof_blob'],*staging.values(),*permit.values())))
    args=dict(compute_sha=sha,expected_store_sha=doc['store_base'],staging_base=staging['base'],
              staging_commit=staging['commit'],symbol=doc['symbol'],source_archive_ref=source['ref'],
              source=G.Source(source['commit'],source['raw_blob'],source['proof_blob']),
              approval=A.Approval(**permit))
    if 'store_transition' in doc:
        A._transition_pins(doc['store_base'],doc['store_transition'])
        args['store_transition']=doc['store_transition']
    return args,window


def _ensure_object(repo,oid):
    need(S.oid(oid))
    if S.git(repo,'cat-file','-e',oid+'^{commit}',allow_fail=True).returncode:
        shared._fetch(repo,oid)
    need(S.val(repo,'cat-file','-t',oid)=='commit')


def _protected_object(repo,ref,oid):
    need(S.oid(oid) and S.remote(repo,ref)==oid)
    _ensure_object(repo,oid)
    need(S.remote(repo,ref)==oid)


def _receipt(repo,sha,commitment):
    ref=RECEIPT_PREFIX+sha+'/'+commitment
    oid=S.remote(repo,ref)
    _protected_object(repo,ref,oid)
    args,window=bound_receipt(S.read(repo,oid,RECEIPT),sha,commitment)
    parent=args['expected_store_sha']
    need(S.val(repo,'rev-list','--parents','-n1',oid).split()==[oid,parent] and
         S.git(repo,'diff-tree','-r','-z','--no-renames','--name-status',parent,oid).stdout
         ==b'A\0'+RECEIPT.encode()+b'\0')
    return ref,oid,args,window


def _verified_attempt(store,ref,oid,identity,receipt_oid,*,run_id=None):
    need(S.oid(oid))
    _ensure_object(store,oid)
    need(S.val(store,'rev-list','--parents','-n1',oid)==oid and
         S.val(store,'ls-tree','-r','--name-only',oid)=='request.json')
    raw=S.read(store,oid,'request.json')
    need(type(raw) is bytes and 0<len(raw)<=4096)
    body=S.parse(raw)
    expected={'schema_version','identity','payload_sha','run_id'}
    need(type(body) is dict and set(body)==expected and type(body['schema_version']) is int
         and body['schema_version']==1 and body['identity']==identity and body['payload_sha']==receipt_oid
         and type(body['run_id']) is str and re.fullmatch(r'[1-9][0-9]{0,19}',body['run_id'])
         and (run_id is None or body['run_id']==run_id) and S.remote(store,ref)==oid)


def _clock():
    return datetime.now(timezone.utc)


def _run_bound(compute,store,sha,rid,receipt_ref,receipt_oid,inputs,window,*,clock=_clock):
    archive=inputs['source_archive_ref']
    source=inputs['source'].commit
    _protected_object(store,archive,source)
    head=S.remote(store,S.MAIN)
    need(S.oid(head))
    _ensure_object(store,head)
    ident='historical-regular-ohlc-'+inputs['symbol']
    attempt_ref=once.request_ref(_ONCE,G.DAY,ident)
    attempt_identity=dict(route=_ONCE,request_day=G.DAY,request_id=ident)

    def owner_guard():
        return S.remote(store,receipt_ref)==receipt_oid and S.remote(store,archive)==source

    prior_attempt=S.remote(store,attempt_ref)
    if prior_attempt is not None:
        need(S.remote(store,S.TAG+head)==head)
        _verified_attempt(store,attempt_ref,prior_attempt,attempt_identity,receipt_oid)
        # Only independent, complete market/claim/tag readback is a no-op.
        # Never re-open the staged or permit branches, renew approval or write.
        _,identity,_=A._scope(store,**inputs)
        scope=S.sha(b'retained-regular-ohlc-historical-slot/v1\0'+S.encode(identity))
        claim=S.remote(store,A.CLAIM_PREFIX+scope)
        need(S.oid(claim))
        _ensure_object(store,claim)
        return A.verify_completed(store,compute,owner_guard=lambda:
                                  owner_guard() is True and S.remote(store,attempt_ref)==prior_attempt,**inputs)

    base=inputs['expected_store_sha']
    need(head==base and window.start<=clock()<window.end and owner_guard() is True)
    tagged_input=A.require_store_origin(store,base,inputs.get('store_transition'))
    stage=inputs['staging_commit']
    approval=inputs['approval'].commit
    _protected_object(store,STAGE_PREFIX+stage,stage)
    _protected_object(store,PERMIT_PREFIX+approval,approval)
    prepared=A.prepare(store,compute,now=clock(),**inputs)
    need(prepared.tagged_input==tagged_input)

    def fresh_guard():
        need(owner_guard() is True and S.remote(store,STAGE_PREFIX+stage)==stage and
             S.remote(store,PERMIT_PREFIX+approval)==approval and A._origin_refs(store,base,tagged_input) and
             S.remote(store,prepared.claim_ref) is None)
        at=clock()
        return window.start<=at<window.end and prepared.valid_from<=at<prepared.expires

    need(fresh_guard() is True)
    reserved=once.reserve(store,route=_ONCE,request_day=G.DAY,request_id=ident,
                          payload_sha=receipt_oid,run_id=rid,authority=fresh_guard)
    need(reserved=='reserved')  # unconfirmed/existing here may never reach publication
    admitted_attempt=S.remote(store,attempt_ref)
    _verified_attempt(store,attempt_ref,admitted_attempt,attempt_identity,receipt_oid,run_id=rid)

    def write_guard():
        return S.remote(store,attempt_ref)==admitted_attempt and fresh_guard() is True

    return A._publish_prepared(store,prepared,owner_guard=write_guard,clock=clock,
                               archive=archive,expected_source=source)


def run(compute,store,env):
    sha,rid,commitment=public_request(env)
    with LEGACY._environment():
        LEGACY._source(compute,sha)
        # Fail without opening Store when the dedicated signer is not enrolled.
        A.load_owner_policy(compute,sha,require_head=True)
    token=env.get('MARKET_DATA_STORE_TOKEN','')
    need(type(token) is str and re.fullmatch(r'[A-Za-z0-9_.-]{8,4096}',token))
    with LEGACY._environment(token):
        private_identity(token)
        S.val(store,'init','--quiet')
        S.val(store,'remote','add','origin',LEGACY.STORE_URL)
        LEGACY._require_origins(compute,store)
        ref,oid,inputs,window=_receipt(store,sha,commitment)
        return _run_bound(compute,store,sha,rid,ref,oid,inputs,window)


def main():
    try:
        with LEGACY._quiet(),TemporaryDirectory(prefix='historical-regular-ohlc-private-') as directory:
            root=Path(directory).resolve()
            result=run(Path(__file__).resolve().parents[1],root,dict(os.environ))
        need(result.status in ('published','already_published'))
        print('HISTORICAL_REGULAR_OHLC_'+result.status.upper())
        return 0
    except Exception:
        print('HISTORICAL_REGULAR_OHLC_STOP_INSPECT_NO_RETRY')
        return 1


if __name__=='__main__':
    raise SystemExit(main())
