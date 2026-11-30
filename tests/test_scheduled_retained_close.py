"""Synthetic local scheduled primary -> signed retained source -> atomic Store."""
import base64
from datetime import datetime
from pathlib import Path
import json
import subprocess
from unittest.mock import patch

from scripts import market_data_store
from scripts import market_data_collectors as C
from scripts import build_store_publication_manifest as M
from scripts import ordinary_retained_close as R
from scripts import retained_price_only_slots as S
from scripts import retained_price_only_source_policy as P
from scripts import retained_price_only_source_trust as T
from scripts import verify_store_publication as V

DAY='2026-11-27'
ACCOUNTING='2026-11-30'
SYMBOL='IWM'
ISIN='US0000000001'
ISSUED='2026-11-30T10:10:00Z'
NOW=datetime.fromisoformat('2026-11-30T12:05:00+00:00')
LIC='d'*64
IDENT=dict(mic='ARCX',symbol=SYMBOL,asset_class='etf',currency='USD',session='regular',
           basis=S.AS_TRADED)
SOURCE='eodhd_eod'
URL='https://eodhd.com'
OPENSSL=next(str(p) for p in map(Path,('/opt/homebrew/opt/openssl@3/bin/openssl','/usr/bin/openssl')) if p.is_file())


BODY=b'[{"date":"2026-11-27","open":14.00,"high":15.40,"low":13.90,"close":15.21,"adjusted_close":13.02}]'

def fixture(tmp, *, standing=True, primary_present=False, signature_valid=True, stale=False, source_ready=True,hosted_mapping=False):
    origin,repo,compute=(tmp/path for path in ('remote','store','compute'))
    for p in (origin,repo,compute):p.mkdir()
    S.val(origin,'init','--bare','-qb','main'); S.val(repo,'init','-qb','main')
    S.val(compute,'init','-qb','main'); S.val(repo,'remote','add','origin',str(origin))
    write=lambda p,b:(p.parent.mkdir(parents=True,exist_ok=True),p.write_bytes(b))
    scope=IDENT|{'trade_date':DAY}
    trust_key=dict(issuer='fixture_ordinary',public_key_der=base64.b64encode(bytes.fromhex(
        '302a300506032b6570032100d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a')).decode(),
        not_before='2026-11-30T09:00:00Z',not_after='2027-01-01T00:00:00Z',
        allowed_source_ids=[SOURCE],allowed_license_sha256=LIC)
    trust_key.update({'allowed_identity':IDENT,'use':'ordinary_scheduled_retained_close_v1','listing_isin':ISIN} if standing
                     else {'allowed_slots':[S.slot_key(scope,scheduled=True).rsplit('/',1)[-1]]})
    write(compute/T.TRUST_PATH,S.encode(dict(kind='retained_price_source_issuers',schema_version=1,keys=[trust_key])))
    profiles=[dict(source_id=s,provider_identity=p,origin=o,role='corroboration_only',
       adapter='offline_public_web_crosscheck',license_sha256=None,valid_from=None,valid_until=None)
       for s,(p,o) in P.WEB.items()]
    profiles.append(dict(source_id=SOURCE,provider_identity='eodhd',origin=URL,
        role='admission_eligible',adapter=P.LICENSED,license_sha256='e'*64,
        valid_from='2026-11-01T00:00:00Z',valid_until='2027-01-01T00:00:00Z'))
    write(compute/P.POLICY_PATH,S.encode(dict(kind='retained_price_only_source_eligibility',schema_version=1,profiles=profiles)))
    if hosted_mapping:
        mapping=S.parse((Path(__file__).resolve().parents[1]/R.LISTINGS).read_bytes())
        write(compute/R.LISTINGS,S.encode(mapping|{'listings':[mapping['listings'][0]|{'isin':ISIN}]}))
    write(compute/'config/collection-universe.json',S.encode({'daily_series':[{'symbol':SYMBOL,'asset_class':'etf'}]}))
    S.val(compute,'add','.'); S.val(compute,'commit','-qm','synthetic release')
    pin=S.val(compute,'rev-parse','HEAD')
    rows=[dict(trade_date='2026-11-25',open=10,high=12,low=9,close=11,volume=5)]
    if primary_present:rows.append(rows[0]|{'trade_date':DAY})
    market_data_store.append_daily_bars(repo/'data/market-data',provider='twelve_data_basic',
        symbol=SYMBOL,asset_class='etf',series_semantics='daily_regular_ohlcv',bars=rows)
    S.val(repo,'add','.'); S.val(repo,'commit','-qm','primary prior')
    prior=S.val(repo,'rev-parse','HEAD'); S.val(repo,'push','-q','origin','main')
    # Exercise the actual production collector and manifest producer with the
    # whole reviewed ordinary universe but no primary key/provider requests.
    runtime=json.loads((Path(__file__).resolve().parents[1]/'config/collection-universe.json').read_bytes())
    listed=runtime['daily_series']
    env={'GITHUB_RUN_ID':'900','GITHUB_RUN_ATTEMPT':'1','GITHUB_EVENT_NAME':'schedule',
        'GITHUB_REPOSITORY':'yuatom/stock-market-data','GITHUB_WORKFLOW':'Market Data Collector','TWELVE_DATA_API_KEY':'',
        'MARKET_DATA_COMPUTE_SHA':pin,'MARKET_DATA_STORE_INPUT_SHA':prior}
    config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
        'twelve_data_daily':{'history_outputsize':500,'bootstrap_minimum_records':1}}}
    watchlist={'core_watchlist':[r['symbol'] for r in listed],'instruments':{r['symbol']:r for r in listed}}
    with patch.dict(C.os.environ,env,clear=False),patch.object(C,'fetch_twelve_daily') as fetch, \
            patch.object(C,'consume_twelve_credit') as debit:
        result=C.collect_previous_session_eod(trade_date=ACCOUNTING,store_root=repo/S.ROOT,
            watchlist=watchlist,completeness={},config=config,access={},scheduled_target_guard=True,now_et=NOW)
        fetch.assert_not_called();debit.assert_not_called()
    assert result['symbols_requested']==len(listed)-1 and result['target_eod_session']==DAY
    assert result['ordinary_final_price_states'][SYMBOL]==('target_present' if primary_present else 'verified_gap')
    if not primary_present:
        assert result['target_eod_unqualified_count']==len(listed)-1
    result_file=tmp/'collector-output';result_file.write_text(json.dumps(result)+'\n')
    actual_manifest=M.build_manifest(store_root=repo/S.ROOT,result_file=result_file,request_id='',
        trade_date=ACCOUNTING,stage='previous_session_eod')
    assert actual_manifest
    mp=S.ROOT+actual_manifest.relative_to(repo/S.ROOT).as_posix()
    S.val(repo,'add','.');S.val(repo,'commit','-qm','primary completed');S.val(repo,'push','-q','origin','main')
    final=S.val(repo,'rev-parse','HEAD')
    verified=V.verify_publication(repo,final,required_manifest=mp)
    assert final!=prior
    if source_ready:
        issue_source(tmp,repo,pin,prior,scope,signature_valid=signature_valid,stale=stale)
    return repo,origin,compute,pin,prior,final,verified,mp,scope


def issue_source(tmp,repo,pin,prior,scope,*,signature_valid=True,stale=False,body=BODY):
    obs=S.encode(scope|dict(schema_version=2,kind='licensed_regular_daily_price_observation',
        scheduled_close_et='13:00',close_decimal='15.21',source_id=SOURCE,url=URL,
        observed_at='2026-11-30T10:09:00Z',source_basis=S.AS_TRADED_SOURCE_BASIS))
    raw_path='reconciliation-evidence/synthetic-eodhd.json'
    body=base64.b64encode(body).decode()
    raw=S.encode(scope|dict(schema_version=2,kind=P.LICENSED,scheduled_close_et='13:00',
        close_decimal='15.21',provider_identity='eodhd',provider_symbol=SYMBOL+'.US',body_base64=body,identity_binding=dict(symbol=SYMBOL,asset_class='etf',currency='USD',mic='ARCX',
            isin=ISIN,listing_as_of_trade_date=DAY),
        listing_rows_base64=base64.b64encode(S.encode([dict(Code=SYMBOL,Country='USA',Exchange='NYSE ARCA',
            Currency='USD',Type='ETF',Isin=ISIN)])).decode()))
    digest=S.slot_key(scope,scheduled=True).rsplit('/',1)[-1]
    proof=S.encode(dict(schema_version=1,kind='qualified_vendor_observations',status='independently_approved_price_only',
        issuer='fixture_ordinary',compute_sha=pin,approved_slots=[digest],issued_at=ISSUED,
        expires_at='2026-11-30T11:00:00Z' if stale else '2026-11-30T12:30:00Z',
        observations=[dict(trade_date=DAY,source_id=SOURCE,observation_sha256=S.sha(obs),raw_path=raw_path,
                           raw_blob=S.blob(raw),raw_sha256=S.sha(raw),license_sha256=LIC)]))
    key=tmp/'synthetic-pkcs8'; data=tmp/'synthetic-signed-data'; sig=tmp/'synthetic-signature'
    key.write_bytes(bytes.fromhex('302e020100300506032b657004220420'
        '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60'))
    data.write_bytes(T.DOMAIN+proof)
    subprocess.run([OPENSSL,'pkeyutl','-sign','-inkey',str(key),'-keyform','DER','-rawin',
                    '-in',str(data),'-out',str(sig)],check=True,capture_output=True)
    source=S._commit(repo,prior,{R.SOURCE_PROOF:proof,R.SOURCE_SIGNATURE:sig.read_bytes() if signature_valid else bytes(64),
                                 S.evidence_path(scope,SOURCE,scheduled=True):obs,raw_path:raw})
    S.val(repo,'push','-q','origin',source+':'+R.source_ref(pin,IDENT,DAY))


def test_schedule_publishes_real_singleton_with_same_run_parent(tmp_path):
    repo,remote,compute,pin,prior,parent,verified,manifest,scope=fixture(tmp_path)
    with patch.object(T,'OPENSSL',OPENSSL),patch.object(R,'current',return_value=NOW):
        assert R.publish_after_primary(compute,repo,pin,ACCOUNTING,'900',verified,manifest,prior)=='published'
    head=S.val(remote,'rev-parse','main')
    assert head!=parent and S.val(remote,'rev-parse','main^')==parent
    assert S.val(remote,'rev-parse',S.TAG+head)==head
    row=S.parse(S.read(remote,head,S.ROOT+S.record_path(scope,scheduled=True)))
    assert row['symbol']==SYMBOL and row['close_decimal']=='15.21' and 'volume' not in row and 'ohlc' not in row
    claim=S.parse(S.read(remote,S.val(remote,'rev-parse',S.slot_key(scope,scheduled=True)),'claim.json'))
    published_manifest=S.parse(S.read(remote,head,claim['manifest']))
    import re
    assert re.fullmatch(r'retained-price-only-[a-f0-9]{32}',published_manifest['request_id'])
    assert published_manifest['request_id']==R.manifest_request_id(row)
    assert claim['publication_proof']['run_id']=='900'
    assert claim['publication_proof']['kind']=='ordinary_scheduled_retained_close_v1'
    assert claim['publication_proof']['primary_store_commit']==parent


def test_schedule_default_and_invalid_or_primary_present_do_not_write(tmp_path):
    for i,(option,expected) in enumerate([({'standing':False},'unconfigured'),({'primary_present':True},'primary_present'),
        ({'signature_valid':False},'held'),({'stale':True},'held')]):
        p=tmp_path/str(i);p.mkdir()
        repo,remote,compute,pin,prior,parent,verified,manifest,scope=fixture(p,**option)
        before=S.val(remote,'show-ref')
        with patch.object(T,'OPENSSL',OPENSSL),patch.object(R,'current',return_value=NOW):
            assert R.publish_after_primary(compute,repo,pin,ACCOUNTING,'900',verified,manifest,prior)==expected
        assert S.val(remote,'show-ref')==before


def test_wrong_run_or_input_cannot_reuse_durable_primary(tmp_path):
    repo,remote,compute,pin,prior,parent,verified,manifest,scope=fixture(tmp_path)
    before=S.val(remote,'show-ref')
    with patch.object(T,'OPENSSL',OPENSSL),patch.object(R,'current',return_value=NOW), \
            patch.object(R.D,'_fetch') as source_fetch:
        for run,first in [('901',prior),('900',parent)]:
            assert R.publish_after_primary(compute,repo,pin,ACCOUNTING,run,verified,manifest,first)=='held'
        source_fetch.assert_not_called()
    assert S.val(remote,'show-ref')==before
