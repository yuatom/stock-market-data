"""Exact owner-confirmed historical Close partial recovery under existing Store lock.

Durable claim survives request/run/accounting day changes and uncertain HTTP.
This path retains evidence only; it never replaces the live Close snapshot.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import unquote, urlencode

import admit_market_data_baseline as budget_owner
import market_data_collectors as collectors
from close_minute_supplement import assess, FEED
from close_session_window import candidate_close_window
from dynamic_daily_owner import blob, encode
from raw_response_evidence import MAX_RAW_BYTES, _load
from reviewed_equity_calendar import scheduled_close
from market_data_collection import ET, _maintenance_close_prior, _window_bounds

MODE = 'historical_close_minute_supplement'
OWNER = 'yuatom'
COMPUTE = 'yuatom/stock-market-data'
WORKFLOW = COMPUTE+'/.github/workflows/market-data-collector.yml@refs/heads/main'
RECEIPT = 'reconciliation-authority/historical-close-minute.json'
DATA = 'data/market-data/'
REQUIRED_SCOPE = set('provider symbol currency exchange mic_code type session trade_date start end interval'.split())
SHA = re.compile(r'[a-f0-9]{40}\Z')
HASH = re.compile(r'[a-f0-9]{64}\Z')
# Independently reviewed listing identities; receipt content cannot add a venue.
# Twelve: /markets/247949/stock/nyse/tme and /markets/751032/etf/nyse/uup.
# These expose MIC, currency and instrument type, not a validated API display
# exchange literal. Venue selection must use the exact reviewed MIC.
REVIEWED_LISTINGS={
    'TME': ('USD','XNYS','American Depositary Receipt'),
    'UUP': ('USD','ARCX','ETF'),
}


def need(condition, error='historical_minute_authority_rejected'):
    if not condition:
        raise ValueError(error)


def validate_scope(scope, now):
    need(type(scope) is dict and scope.keys() == REQUIRED_SCOPE)
    for k, pattern in dict(symbol=r'[A-Z][A-Z0-9.-]{0,14}', currency=r'[A-Z]{3}',
                           exchange=r'[A-Z][A-Z0-9 -]{0,30}', mic_code=r'[A-Z0-9]{4}',
                           type=r'(?:ETF|Common Stock|American Depositary Receipt)').items():
        need(type(scope[k]) is str and re.fullmatch(pattern,scope[k]))
    d=scope['trade_date']
    need(type(d) is str and scope['provider']=='twelve_data_basic' and scope['session']=='regular'
         and scope['interval']=='1min' and scheduled_close(d)==scope['end']
         and candidate_close_window(d)=={'start':scope['start'],'end':scope['end']})
    need(d < now.astimezone(ET).date().isoformat(),'historical_minute_not_past_accounting_day')
    need(REVIEWED_LISTINGS.get(scope['symbol'])==tuple(scope[k] for k in ('currency','mic_code','type')),
         'historical_minute_listing_unreviewed')
    need(now.astimezone(ET) >= _window_bounds(d,scope['start'],scope['end'])[1])
    return scope.copy()


def stable_claim(scope):
    # Listing metadata is checked against the approved receipt and raw response,
    # but changing listing labels cannot reset a credited symbol/window claim.
    stable={k:scope[k] for k in ('provider','symbol','session','trade_date','start','end','interval')}
    return hashlib.sha256(b'HISTORICAL-CLOSE-MINUTE-SCOPE-V1\0'+encode(stable)).hexdigest()


def response_may_be_retained(raw, key):
    """Allow only recognizable success wire objects without an echoed key.

    Error/unknown bodies remain unretained. Never rewrite raw evidence, return
    diagnostics containing either string, or treat this as provider validation.
    """
    metadata={'symbol','interval','currency','exchange_timezone','exchange','mic_code','type'}
    prices={'datetime','open','high','low','close'}
    try:
        doc=_load(raw,MAX_RAW_BYTES)
        if (type(doc) is not dict or doc.keys()!={'status','meta','values'} or doc['status']!='ok'
                or type(doc['meta']) is not dict or not doc['meta'].keys()<=metadata
                or not all(type(x) is str for x in doc['meta'].values())
                or type(doc['values']) is not list or len(doc['values'])>90):
            return False
        if any(type(r) is not dict or not prices<=r.keys()<=prices|{'volume'}
               or not all(type(v) is str for v in r.values()) for r in doc['values']):
            return False
        # Compare literal bytes/text, JSON-decoded scalar escapes and bounded
        # %-decodings. Excess nested or malformed percent encoding fails closed.
        def clean(text):
            for _ in range(5):
                if key in text:
                    return False
                decoded=unquote(text,errors='strict')
                if decoded==text:
                    return True
                text=decoded
            return False
        return (clean(raw.decode('utf-8')) and
                all('\\' not in v and clean(k) and clean(v)
                    for row in [doc['meta'],*doc['values']] for k,v in row.items()))
    except (ValueError, UnicodeError):
        return False


class HistoricalMinutePublisher(budget_owner.StorePublisher):
    def __init__(self, store, base, day, run, scope, request_commit):
        super().__init__(store,base,day,run,verify=self.verify_payload)
        self.scope=scope
        ident=stable_claim(scope)
        self.claim=DATA+'collector-state/historical-close-minute/'+ident+'-claim.json'
        self.raw_path=DATA+'collector-state/historical-close-minute/'+ident+'.raw'
        self.candidate_path=DATA+'collector-state/historical-close-minute/'+ident+'-candidate.json'
        self.terminal_path=DATA+'collector-state/historical-close-minute/'+ident+'-terminal.json'
        self.allowed={self.budget_relative,self.claim,self.raw_path,self.candidate_path,self.terminal_path}
        self.request_commit=request_commit
        self.authorization_clock=None
        self.assert_current()
        # Any retained claim, even malformed or without terminal record, stops.
        need(not self.safe_path(self.claim).exists(),'historical_minute_already_claimed')

    def _push_main(self, candidate):
        git=budget_owner.git
        ref='refs/heads/main'
        need(git(self.repo,'rev-list','--parents','-n','1',candidate).split()==[candidate,self.head],
             'historical_minute_non_linear_publication')
        if self.authorization_clock is not None:
            now,expiry=self.authorization_clock
            need(now()<expiry,'historical_minute_authority_expired')
        # Explicit expected-old protocol, not a permissive force push. The
        # sole candidate parent above must be precisely this old main.
        git(self.repo,'push',f'--force-with-lease={ref}:{self.head}','origin',f'{candidate}:{ref}')

    def verify_payload(self, repo, sha, **kwargs):
        # The owner receives a provider key. The verifier and every Git
        # descendant must use the already-reviewed credential-free wrapper.
        need(not kwargs and self.expected_outputs,'historical_minute_unbound_publication')
        args=[sys.executable,str(Path(__file__).with_name('verify_store_publication.py')),
              '--store-root',str(repo),'--expected-commit',sha,'--writer-status','store_persisted',
              '--required-manifest',self.budget_relative]
        receipt=json.loads(budget_owner._run(args,code='durability_failed'))
        expected=[dict(path=DATA+entry['path'],blob_sha=entry['blob_sha']) for entry in self.expected_outputs]
        need(receipt.get('status')=='durability_verified' and receipt.get('writer_status')=='store_persisted'
             and receipt.get('store_commit_sha')==sha and receipt.get('remote_main_sha')==sha
             and receipt.get('durability_ref')==f'refs/tags/market-data-read/{sha}'
             and receipt.get('verified_required_outputs')==expected,
             'historical_minute_unbound_publication')
        manifest=json.loads(budget_owner.git(repo,'show',f'{sha}:{self.budget_relative}'))
        need(manifest.get('stage')==MODE and manifest.get('request_id')==self.request_id
             and manifest.get('trade_date')==self.day
             and manifest.get('required_outputs')==self.expected_outputs,
             'historical_minute_unbound_publication')
        return receipt

    def publish(self, paths, **kwargs):
        if paths==[self.budget_relative]:
            if self.authorization_clock is not None:
                now, expiry=self.authorization_clock
                need(now()<expiry,'historical_minute_authority_expired')
            claim=self.safe_path(self.claim)
            need(not claim.exists(),'historical_minute_already_claimed')
            claim.parent.mkdir(parents=True,exist_ok=True)
            claim.write_bytes(encode(dict(schema_version=1,mode=MODE,scope=self.scope,
                request_commit=self.request_commit,accounting_day=self.day,
                state='CONSERVATIVE_RESERVATION_NO_AUTOMATIC_RETRY')))
            paths=[self.budget_relative,self.claim]
        ledger=self.safe_path(self.budget_relative)
        value=_load(ledger.read_bytes(),MAX_RAW_BYTES)
        value.update(stage=MODE,request_id=self.request_id,trade_date=self.day,required_outputs=[
            dict(path=x.removeprefix(DATA),blob_sha=blob(self.safe_path(x).read_bytes()))
            for x in sorted(paths) if x!=self.budget_relative])
        self.expected_outputs=value['required_outputs']
        ledger.write_bytes(encode(value))
        return super().publish(paths,**kwargs)


def bound_request(store, compute_sha, commitment, now):
    need(HASH.fullmatch(commitment or ''))
    ref=f'refs/heads/reconciliation-receipts/historical-close-minute/{compute_sha}/{commitment}'
    git=budget_owner.git
    match=git(store,'ls-remote','--refs','origin',ref).split()
    need(len(match)==2 and SHA.fullmatch(match[0]) and match[1]==ref)
    oid=match[0]
    git(store,'fetch','--quiet','--no-tags','--no-recurse-submodules','origin',oid)
    need(git(store,'rev-parse','FETCH_HEAD')==oid)
    tree=git(store,'ls-tree',oid,'--',RECEIPT)
    need(re.fullmatch(r'100644 blob [a-f0-9]{40}\t'+re.escape(RECEIPT),tree))
    raw=(git(store,'show',oid+':'+RECEIPT)+'\n').encode()
    need(blob(raw)==tree.split()[2] and hashlib.sha256(b'HISTORICAL-CLOSE-MINUTE-REQUEST-V1\0'+raw).hexdigest()==commitment)
    doc=_load(raw,16384)
    need(encode(doc)==raw and type(doc) is dict and doc.keys()=={
        'schema_version','mode','compute_sha','store_base','valid_until','nonce','scope','incumbent_path','incumbent_blob'})
    need(type(doc['schema_version']) is int and doc['schema_version']==1 and doc['mode']==MODE
         and doc['compute_sha']==compute_sha and SHA.fullmatch(doc['store_base'])
         and HASH.fullmatch(doc['nonce']) and doc['nonce']!='0'*64 and SHA.fullmatch(doc['incumbent_blob']))
    expiry=datetime.fromisoformat(doc['valid_until'])
    need(expiry.tzinfo is not None and 0 < (expiry-now).total_seconds() <= 1800)
    base=doc['store_base']
    need(git(store,'rev-list','--parents','-n','1',oid).split()==[oid,base]
         and not git(store,'ls-tree',base,'--',RECEIPT)
         and git(store,'diff-tree','-r','--no-renames','--name-status',base,oid)=='A\t'+RECEIPT)
    return oid,doc,expiry


def execute(store, compute, env, *, clock=lambda:datetime.now(timezone.utc)):
    sha=env.get('GITHUB_SHA','')
    run=env.get('GITHUB_RUN_ID','')
    need(SHA.fullmatch(sha) and re.fullmatch(r'[1-9][0-9]{0,19}',run)
         and all(env.get(k)==v for k,v in dict(GITHUB_EVENT_NAME='workflow_dispatch',
            GITHUB_REPOSITORY=COMPUTE,GITHUB_REF='refs/heads/main',GITHUB_ACTOR=OWNER,
            GITHUB_TRIGGERING_ACTOR=OWNER,GITHUB_ACTOR_ID='10399225',GITHUB_RUN_ATTEMPT='1',
            GITHUB_WORKFLOW_REF=WORKFLOW,GITHUB_WORKFLOW_SHA=sha).items()))
    now=clock()
    oid,receipt,expiry=bound_request(store,sha,env.get('HISTORICAL_MINUTE_COMMITMENT'),now)
    scope=validate_scope(receipt['scope'],now)
    day=now.astimezone(ET).date().isoformat()
    writer=HistoricalMinutePublisher(store,receipt['store_base'],day,run+'-1',scope,oid)
    writer.authorization_clock=(clock, expiry)
    root=writer.repo/DATA
    date,start,end=(scope[k] for k in ('trade_date','start','end'))
    refs,_,_=_maintenance_close_prior(root,date,start,end)
    refs=[r for r in refs if r.get('symbol')==scope['symbol'] and r.get('provider')==scope['provider']
          and r.get('window')==f'{start}-{end}']
    need(len(refs)==1 and refs[0]['path']==receipt['incumbent_path'] and refs[0]['blob_sha']==receipt['incumbent_blob'])
    incumbent=collectors._verify_local_blob(root,receipt['incumbent_path'],receipt['incumbent_blob'])
    listing={k:scope[k] for k in ('currency','exchange','mic_code','type')}
    # Listing must be independently present on the exact incumbent retained
    # capture, not inferred from the newly approved request or matching prices.
    # Legacy regular captures generally omit this field and cannot qualify.
    source_listing=incumbent.get('source_listing')
    if source_listing is not None:
        need(type(source_listing) is dict and source_listing==listing,
             'historical_minute_incumbent_listing_conflict')
    # Before reserving, prove independently retained capture is truly partial.
    synthetic_empty=json.dumps(dict(status='ok',meta=dict(symbol=scope['symbol'],interval='1min',
          exchange_timezone=ET.key,**listing),values=[])).encode()
    assess(incumbent,synthetic_empty,symbol=scope['symbol'],expected_listing=listing,
           trade_date=date,start_et=start,end_et=end)
    access=collectors.load_yaml(compute/'config/market-data-collector-access.yaml')
    conf=collectors.load_yaml(compute/'config/market-data-store.yaml')
    spec=access['twelve_data_basic']
    key=env.get(spec['api_key_env'])
    need(key and spec['interval_intraday']=='1min' and spec['intraday_timezone']==ET.key)
    budget=conf['collector']['budgets']['twelve_data_basic']
    deadline=time.monotonic()+120
    debit=budget_owner.debit_before_request(budget_owner.load_helpers(),writer,root,day,budget,
        clock=clock,compute=compute,compute_sha=sha,deadline=deadline)
    def before():
        budget_owner.guard_provider_request(writer,debit,compute,sha,day,clock=clock,deadline=deadline)
        need(clock()<expiry and writer.safe_path(writer.claim).exists())
    q=urlencode(dict(symbol=scope['symbol'],mic_code=scope['mic_code'],
        type=scope['type'],interval='1min',timezone=ET.key,prepost='false',order='asc',
        start_date=f'{date} {start}:00',end_date=f'{date} {end}:00',format='JSON',apikey=key))
    raw=collectors._http_raw(spec['base_url']+spec['time_series_path']+'?'+q,before_request=before,
        maximum_bytes=MAX_RAW_BYTES,timeout=int(access['http']['timeout_seconds']),
        user_agent=access['http']['user_agent'])
    writer.assert_current()
    if not response_may_be_retained(raw,key):
        terminal=writer.safe_path(writer.terminal_path)
        need(not terminal.exists())
        status='unretained_response_stop_no_retry'
        terminal.write_bytes(encode(dict(schema_version=1,mode=MODE,status=status,
            automatic_retry_allowed=False,
            claim_blob_sha=blob(writer.safe_path(writer.claim).read_bytes()))))
        writer.publish([writer.budget_relative,writer.claim,writer.terminal_path])
        return {'status':status,'production_capture_changed':False}
    raw_file=writer.safe_path(writer.raw_path)
    need(not raw_file.exists())
    raw_file.write_bytes(raw)
    paths=[writer.budget_relative,writer.claim,writer.raw_path]
    try:
        selected=assess(incumbent,raw,symbol=scope['symbol'],expected_listing=listing,trade_date=date,
            start_et=start,end_et=end)
    except ValueError:
        writer.publish(paths)
        return {'status':'rejected_response_retained_no_retry','production_capture_changed':False}
    if source_listing is None:
        writer.publish(paths)
        return {'status':'incumbent_listing_unproven_raw_only','production_capture_changed':False}
    if selected.replacement_facts:
        candidate=writer.safe_path(writer.candidate_path)
        need(not candidate.exists())
        # Canonical capture-shaped object. No selector or latest snapshot is
        # modified. Subsequent reading must pin this exact durable commit/blob.
        candidate.write_bytes(encode(dict(schema_version=1,capture_id=stable_claim(scope),
            trade_date=date,session='regular',provider=scope['provider'],feed_scope=FEED,
            window={'start':start,'end':end},generated_at=clock().isoformat(),
            actual_data_cutoff=selected.replacement_facts[-1]['source_timestamp'],missing_symbols=[],
            qualified_facts=list(selected.replacement_facts),
            recovery_provenance=dict(scope=scope,raw_sha256=hashlib.sha256(raw).hexdigest(),
                incumbent_path=receipt['incumbent_path'],incumbent_blob=receipt['incumbent_blob'],
                approved_receipt_commit=oid,published_as_close_snapshot=False))))
        paths.append(writer.candidate_path)
    writer.publish(paths)
    return {'new_minutes':len(selected.new_minutes),'unknown_minutes':len(selected.remaining_unknown),
            'single_capture_complete':bool(selected.replacement_facts),'production_capture_changed':False}



if __name__=='__main__':
    try:
        result=execute(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve(),os.environ)
    except Exception:
        raise SystemExit('HISTORICAL_MINUTE_STOPPED_INSPECT_NO_RETRY') from None
    print(json.dumps(result,sort_keys=True))
