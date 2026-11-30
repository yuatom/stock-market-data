"""Consume a standing-qualified retained ordinary close after today's ordinary publish.

Source grants approve the bytes and purpose, not a write parent. The existing
one-writer scheduled job derives that parent from its own durable readback.
No vendor transport, acquisition credential, per-write authorization, or retry.
"""
from datetime import datetime, timezone
import base64
import json
import re

from scripts import retained_price_only_dispatch as D
from scripts import retained_price_only_slots as S
from scripts import retained_price_only_source_policy as P
from scripts import retained_price_only_source_trust as T
from scripts.reviewed_equity_calendar import previous_eligible_eod_session, scheduled_close

SOURCE='eodhd_eod'
URL='https://eodhd.com'
SOURCE_PROOF=D.SOURCE_PROOF
SOURCE_SIGNATURE=D.SOURCE_SIGNATURE

LISTINGS='config/ordinary-retained-listings.json'


def operating_listing(compute,pin,identity,isin,target):
    if (raw:=S.read(compute,pin,LISTINGS)) is None:
        return None
    S.need(type(raw) is bytes and 0<len(raw)<=32768)
    document=S.parse(raw)
    S.need(set(document)=={'schema_version','kind','listings'} and
           type(document['schema_version']) is int and document['schema_version']==1 and
           document['kind']=='reviewed_ordinary_retained_listing_registry')
    entries=[item for item in document['listings'] if item['symbol']==identity['symbol']]
    S.need(len(entries)==1)
    item=entries[0]
    S.need(set(item)==set(P.LISTING_FIELDS) and all(item[k]==identity[k] for k in ('symbol','asset_class','mic','currency'))
           and item['isin']==isin and P.reviewed_listing(item,identity|{'trade_date':target}))
    return item



def current():
    return datetime.now(timezone.utc)


def source_ref(pin, identity, target):
    S.need(S.oid(pin))
    scope=S.slot_key(identity|{'trade_date':target},scheduled=True).rsplit('/',1)[-1]
    return D.SOURCE_PREFIX+S.sha(b'ordinary-scheduled-retained-close/v1\0'+S.encode([pin,scope]))


def manifest_request_id(row):
    scope=S.slot_key(row,scheduled=True).rsplit('/',1)[-1]
    return 'retained-price-only-'+S.sha(b'ordinary-retained-publication/v1\0'+scope.encode('ascii'))[:32]


def gap_paths(symbol,scope):
    protected=[]
    for provider in ('twelve_data_basic','stockanalysis_spglobal_historical_html'):
        protected.extend((S.ROOT+f'series/daily/{provider}/{symbol}',
                          S.ROOT+f'series-active/daily/{provider}/{symbol}.json'))
    record=S.ROOT+S.record_path(scope,scheduled=True)
    stem=S.key(scope,scheduled=True)
    locator='-'.join(stem[k] for k in ('mic','symbol','session','basis','trade_date'))
    protected.extend((record,record.removesuffix('.json'),
                      S.ROOT+'collector-state/reusable-price-only-'+locator+'.json'))
    return tuple(protected)


def publish_after_primary(compute,repo,pin,accounting_day,run_id,verified,manifest,primary_input,*,expected_raw=None,same_invocation=lambda:True,publication_head=None,catchup_origin=None):
    push_may_have_run=False
    try:
        S.need(S.oid(pin) and S.val(compute,'rev-parse','HEAD')==pin and
               type(run_id) is str and re.fullmatch(r'[1-9][0-9]{0,19}',run_id))
        now=current()
        trust_raw=S.read(compute,pin,T.TRUST_PATH)
        keys=S.parse(trust_raw)['keys']
        grants=[k for k in keys if k.get('use')==T.SCHEDULED_USE]
        if not grants:
            return 'unconfigured'
        S.need(len(grants)==1 and S.stamp(grants[0]['not_before'])<=now<S.stamp(grants[0]['not_after']))
        grant=grants[0]
        primary_key=grant['allowed_identity']
        symbol=primary_key['symbol']
        actual_universe=json.loads(S.read(compute,pin,'config/collection-universe.json'))['daily_series']
        spec=[item for item in actual_universe if item['symbol']==symbol]
        S.need(len(spec)==1 and spec[0]['asset_class']==primary_key['asset_class'])
        original=verified['store_commit_sha']
        base=original if publication_head is None else publication_head
        S.need(verified['status']=='durability_verified' and verified['remote_main_sha']==original and
               S.oid(original) and S.oid(base) and verified['durability_ref']==S.TAG+original and
               verified['verified_required_outputs'] and S.remote(repo,S.TAG+original)==original and
               S.remote(repo,S.MAIN)==base and S.remote(repo,S.TAG+base)==base)
        if publication_head is None:
            S.need(S.val(repo,'rev-parse','HEAD')==base)
        manifest_raw=S.read(repo,original,manifest)
        identity=S.parse(manifest_raw)
        expected_event='schedule'
        expected_request=f'scheduled-{accounting_day}-previous_session_eod'
        if catchup_origin is not None:
            S.need(symbol=='IWM' and primary_key['mic']=='ARCX' and primary_key['currency']=='USD' and
                   primary_key['asset_class']=='etf' and primary_key['session']=='regular' and
                   primary_key['basis']==S.AS_TRADED and
                   catchup_origin.get('kind')=='verified_original_premarket_control_v1' and
                   re.fullmatch(r'[1-9][0-9]{0,19}',catchup_origin['source_run_id']))
            expected_event='workflow_run'
            expected_request=f"ordinary-pre-catchup-{accounting_day}-{catchup_origin['source_run_id']}"
        S.need(identity['stage']=='previous_session_eod' and identity['trade_date']==S.day(accounting_day) and
               identity['request_id']==expected_request and
               verified['verified_required_outputs']==[{'path':S.ROOT+r['path'],'blob_sha':r['blob_sha']}
                                                     for r in identity['required_outputs']])
        token=S.sha((run_id+'-1').encode('ascii'))[:16]
        diagnostic=f'collector-state/{accounting_day[:7]}/{accounting_day}-previous_session_eod-{token}-conflicts.json'
        raw_diagnostic=S.read(repo,original,S.ROOT+diagnostic)
        S.need(type(raw_diagnostic) is bytes and 0<len(raw_diagnostic)<=256000 and
               {'path':diagnostic,'blob_sha':S.blob(raw_diagnostic)} in identity['required_outputs'])
        detail=json.loads(raw_diagnostic)
        invocation=detail['invocation']
        if catchup_origin is not None:
            S.need(detail.get('ordinary_pre_origin')==catchup_origin and
                   invocation.get('request_id')==expected_request and
                   invocation.get('workflow')=='Ordinary EOD after Premarket')
        progress=detail['ordinary_target_progress']
        target=previous_eligible_eod_session(accounting_day)
        S.need(target is not None and target==progress['target_eod_session'] and
               detail['trade_date']==progress['accounting_et_date']==accounting_day and
               detail['store_input_sha']==primary_input and detail['compute_sha']==pin and
               invocation['event']==expected_event and invocation['run_id']==run_id and
               invocation['run_attempt']=='1' and invocation['invocation_id']==run_id+'-1' and
               invocation['repository']=='yuatom/stock-market-data' and
               invocation['mode']=='previous_session_eod')
        before=S.val(repo,'rev-list','--parents','-n1',original).split()
        S.need(S.oid(primary_input) and before==[original,primary_input] and
               S.read(repo,primary_input,manifest)!=manifest_raw)
        universe={symbol:(primary_key['asset_class'],spec[0].get('ticker_effective_at'))}
        if original!=base:
            from scripts.ordinary_retained_handoff import same_publication_at_head
            S.need(same_publication_at_head(repo,dict(primary_commit=original,manifest=manifest,publication=verified),
                                          base,gap_paths(symbol,primary_key|{'trade_date':target})))
        state=D.ordinary_final_gap_states(repo,base,target,universe=universe)[symbol]
        if state=='native_already_qualified':
            return 'primary_present'
        S.need(state=='verified_exact_target_gap')
        row=primary_key|dict(trade_date=target,schema_version=2,scheduled_close_et=scheduled_close(target),
                       kind='admitted_regular_daily_price_backup',purpose='prior_session_close_only',
                       native_provider_receipt=False)
        ref=source_ref(pin,primary_key,target)
        source=S.remote(repo,ref)
        if source is None:
            return 'missing_source'
        D._fetch(repo,source)
        signed=S.read(repo,source,SOURCE_PROOF)
        signature=S.read(repo,source,SOURCE_SIGNATURE)
        S.need(type(signed) is bytes and 0<len(signed)<=128000)
        proof=S.parse(signed)
        path=S.evidence_path(row,SOURCE,scheduled=True)
        obs=S.read(repo,source,path)
        S.need(type(obs) is bytes and 0<len(obs)<24000)
        fact=S.parse(obs)
        row.update(admitted_at=proof['issued_at'],close_decimal=fact['close_decimal'],
                   evidence=[dict(source_id=SOURCE,path=path,blob_sha=S.blob(obs),sha256=S.sha(obs))])
        package=dict(record=row,observations={path:obs.decode('utf-8')})
        source_urls={SOURCE:URL}
        profiles=P.load_policy(S.read(compute,pin,P.POLICY_PATH))
        selected=P.select(profiles,source_urls,now=now)
        _,_,expiry=D.verify_source_package(repo,ref,source,signed,signature,(package,),trust_raw,pin,
                                            selected,scheduled=True,scheduled_listing=(operating_listing(compute,pin,primary_key,grant['listing_isin'],target)
                                               or grant['listing_isin']),now=now)
        if expected_raw is not None:
            raw_wrapper=S.parse(S.read(repo,source,proof['observations'][0]['raw_path']))
            S.need(type(expected_raw) is bytes and
                   base64.b64decode(raw_wrapper['body_base64'],validate=True)==expected_raw)
        plan=S.plan(repo,base,((row,{path:obs}),),source_urls=source_urls,
            session_close={target:row['scheduled_close_et']},legacy_occupied=set(),request_id=manifest_request_id(row),
            observation_kind='licensed_regular_daily_price_observation',scheduled=True)

        def final_check():
            nonlocal push_may_have_run
            S.need(S.remote(repo,ref)==source)
            t=current()
            allowed=(same_invocation() is True and t<expiry and t<S.stamp(grant['not_after']) and
                     P.select(profiles,source_urls,now=t)==selected)
            push_may_have_run=allowed and not plan.noop
            return allowed

        revision=S.commit_atomically(repo,plan,before_push=final_check,publication_proof={
            'kind':T.SCHEDULED_USE,'compute_sha':pin,'run_id':run_id,'primary_store_commit':base,
            'primary_manifest':manifest,'primary_manifest_blob':S.blob(manifest_raw),'source_commit':source,'source_proof_blob':S.blob(signed)}
            | ({'primary_origin_store_commit':original} if original!=base else {}))
        return 'published' if revision is not None else 'already_retained'
    except S.Hold as exc:
        if push_may_have_run and str(exc)=='RETAINED_PRICE_ONLY_HOLD_INSPECT_NO_RETRY':
            return 'unconfirmed_no_retry'
        return 'held'
    except Exception:
        return 'held'
