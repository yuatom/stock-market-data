"""Release-pinned eligibility policy; approval signatures cannot expand it."""
import base64
from decimal import Decimal
import re
from urllib.parse import urlsplit
from scripts import retained_price_only_slots as slots
from scripts.secondary_daily_adapter import read_eodhd_unadjusted_close, normalize_eodhd_regular_ohlc_candidate, bind_eodhd_regular_listing

POLICY_PATH='config/retained-price-only-source-eligibility.json'
LICENSED='licensed_regular_daily_price_export_v1'
WEB={
    'stockanalysis_spglobal_historical_html':('stockanalysis_spglobal','https://stockanalysis.com'),
    'barchart_raymond_james_historical_html':('barchart_websol','https://raymondjames.websol.barchart.com'),
}
NAME=re.compile(r'[a-z][a-z0-9_]{0,63}\Z')
DIGEST=re.compile(r'[0-9a-f]{64}\Z')
CORROBORATION_DOMAINS=('stockanalysis.com','barchart.com')
BARCHART_API=('barchart_ondemand_history','barchart_ondemand','ondemand.websol.barchart.com')
SPY_BINDING={'isin':'US78462F1030',
    'vendor':'https://eodhd.com/financial-summary/SPY.US',
    'issuer':'https://www.ssga.com/us/en/intermediary/etfs/state-street-spdr-sp-500-etf-trust-spy'}
class PolicyHold(ValueError):pass

def require(value):
    if not value:raise PolicyHold('RETAINED_PRICE_SOURCE_NOT_ELIGIBLE')

def _web(url):
    require(type(url) is str and 0<len(url)<=500)
    u=urlsplit(url)
    require(u.scheme=='https' and u.username is None and u.password is None and u.port is None
            and u.hostname is not None and u.netloc==u.hostname and
            re.fullmatch(r'[a-z0-9]+(?:[.-][a-z0-9]+)+',u.hostname) and not u.fragment)
    return u

def _eodhd_identity(source,provider,origin):
    host=_web(origin).hostname
    reserved=(source=='eodhd_eod' or provider=='eodhd' or host=='eodhd.com' or host.endswith('.eodhd.com'))
    if reserved:
        require((source,provider,origin)==('eodhd_eod','eodhd','https://eodhd.com'))
    return reserved


def load_policy(raw):
    try:
        require(type(raw) is bytes and 0<len(raw)<=16000)
        document=slots.parse(raw)
        require(type(document) is dict and set(document)=={'schema_version','kind','profiles'} and
                type(document['schema_version']) is int and document['schema_version']==1 and
                document['kind']=='retained_price_only_source_eligibility' and
                type(document['profiles']) is list and 2<=len(document['profiles'])<=10)
        out={}
        for p in document['profiles']:
            require(type(p) is dict and set(p)=={'source_id','provider_identity','role','adapter','origin','license_sha256','valid_from','valid_until'})
            source=p['source_id'];provider=p['provider_identity']
            require(type(source) is str and NAME.fullmatch(source) and source not in out and
                    type(provider) is str and NAME.fullmatch(provider))
            u=_web(p['origin']);require(p['origin']==f'https://{u.hostname}')
            _eodhd_identity(source,provider,p['origin'])
            if source in WEB:
                require((provider,p['origin'])==WEB[source] and p['role']=='corroboration_only' and
                        p['adapter']=='offline_public_web_crosscheck' and
                        p['license_sha256'] is None and p['valid_from'] is None and p['valid_until'] is None)
            else:
                licensed_api=(source,provider,u.hostname)==BARCHART_API
                require(licensed_api or not (source==BARCHART_API[0] or provider==BARCHART_API[1]))
                require((licensed_api or not any(u.hostname==domain or u.hostname.endswith('.'+domain)
                                                 for domain in CORROBORATION_DOMAINS)) and
                        provider not in {x[0] for x in WEB.values()} and
                        p['role']=='admission_eligible' and p['adapter']==LICENSED and
                        type(p['license_sha256']) is str and DIGEST.fullmatch(p['license_sha256'])
                        and p['license_sha256']!='0'*64 and slots.stamp(p['valid_from'])<slots.stamp(p['valid_until']))
            out[source]=p
        require(set(WEB)<=set(out));return out
    except Exception:
        raise PolicyHold('RETAINED_PRICE_SOURCE_NOT_ELIGIBLE') from None

def select(policy,source_urls,*,now):
    try:
        require(type(source_urls) is dict and slots.supported_source_ids(source_urls))
        chosen={}
        for name,url in source_urls.items():
            p=policy[name];u=_web(url)
            require(p['role']=='admission_eligible' and p['adapter']==LICENSED and
                    p['origin']==f'https://{u.hostname}' and
                    slots.stamp(p['valid_from'])<=now<slots.stamp(p['valid_until']))
            chosen[name]=p
        count=len(chosen)
        require(len({p['provider_identity'] for p in chosen.values()})==count and
                len({p['origin'] for p in chosen.values()})==count)
        if count==1:
            require(all(url==chosen[name]['origin'] for name,url in source_urls.items()))
        return chosen
    except Exception:
        raise PolicyHold('RETAINED_PRICE_SOURCE_NOT_ELIGIBLE') from None

LISTING_FIELDS=('symbol','asset_class','mic','currency','isin','provider_symbol',
                'provider_listing_url','listing_issuer_url','listing_document_url','reviewed_from_trade_date')


def reviewed_listing(mapping,expected):
    issuer=re.compile(r'https://www\.ishares\.com/us/(?:products|literature)/[A-Za-z0-9/._-]+')
    return (type(mapping) is dict and set(mapping)==set(LISTING_FIELDS) and
            all(mapping[k]==expected[k] for k in ('symbol','asset_class','mic','currency')) and
            (mapping['asset_class'],mapping['mic'],mapping['currency'])==('etf','ARCX','USD') and
            re.fullmatch(r'US[A-Z0-9]{9}[0-9]',mapping['isin']) and
            mapping['provider_symbol']==expected['symbol']+'.US' and
            mapping['provider_listing_url']=='https://eodhd.com/financial-summary/'+mapping['provider_symbol'] and
            issuer.fullmatch(mapping['listing_issuer_url']) and issuer.fullmatch(mapping['listing_document_url']) and
            slots.day(mapping['reviewed_from_trade_date'])<=slots.day(expected['trade_date']))

def import_prices(profile,raw,*,expected,scheduled_close,record_schema_version=1,scheduled_listing=None):
    """Independently resolve one canonical licensed record, never a URL/HTTP."""
    try:
        require(profile['role']=='admission_eligible' and profile['adapter']==LICENSED and
                type(raw) is bytes and 0<len(raw)<=24000)
        obs=slots.parse(raw)
        field=slots.price_field(record_schema_version)
        eodhd_raw=_eodhd_identity(profile['source_id'],profile['provider_identity'],profile['origin'])
        require(not eodhd_raw or expected['basis']==slots.AS_TRADED)
        added={'provider_symbol','body_base64'} if eodhd_raw else set()
        spy=eodhd_raw and expected['symbol']=='SPY'
        if scheduled_listing is not None:
            require(eodhd_raw and expected['mic']=='ARCX' and expected['asset_class']=='etf')
            added.update({'reviewed_listing_mapping'} if type(scheduled_listing) is dict else
                         {'identity_binding','listing_rows_base64'})
        elif spy:
            added.add('identity_binding')
        require(type(obs) is dict and set(obs)==set(expected)|added|{
            'schema_version','kind','provider_identity','scheduled_close_et',field})
        require(type(obs['schema_version']) is int and obs['schema_version']==record_schema_version and
                obs['kind']==LICENSED and obs['provider_identity']==profile['provider_identity'] and
                scheduled_close in ('13:00','16:00') and obs['scheduled_close_et']==scheduled_close and
                slots.key(expected,scheduled=scheduled_listing is not None)==expected and all(obs[k]==v for k,v in expected.items()))
        slots.validate_price_value(record_schema_version,obs[field])
        if eodhd_raw:
            require(profile.get('source_id')=='eodhd_eod' and profile.get('provider_identity')=='eodhd'
                    and profile.get('origin')=='https://eodhd.com' and record_schema_version==2)
            encoded=obs['body_base64']
            require(type(encoded) is str and encoded.isascii())
            body=base64.b64decode(encoded,validate=True)
            require(base64.b64encode(body).decode('ascii')==encoded)
            if type(scheduled_listing) is dict:
                require(obs['reviewed_listing_mapping']==scheduled_listing and reviewed_listing(scheduled_listing,expected)
                        and obs['provider_symbol']==scheduled_listing['provider_symbol'])
                candidate=normalize_eodhd_regular_ohlc_candidate(body,
                    requested_provider_symbol=obs['provider_symbol'],trade_date=expected['trade_date'])
                value=candidate['ohlc']['close']
            elif scheduled_listing is not None:
                expected_listing={k:expected[k] for k in ('symbol','asset_class','mic','currency')}|{'isin':scheduled_listing}
                require(obs['identity_binding']==expected_listing|{'listing_as_of_trade_date':expected['trade_date']})
                listing_b64=obs['listing_rows_base64']
                require(type(listing_b64) is str and listing_b64.isascii())
                listing_raw=base64.b64decode(listing_b64,validate=True)
                require(base64.b64encode(listing_raw).decode('ascii')==listing_b64)
                candidate=normalize_eodhd_regular_ohlc_candidate(body,
                    requested_provider_symbol=obs['provider_symbol'],trade_date=expected['trade_date'])
                value=bind_eodhd_regular_listing(candidate,slots.parse(listing_raw),
                    expected=expected_listing)['ohlc']['close']
            elif spy:
                require(obs['identity_binding']==SPY_BINDING and obs['provider_symbol']=='SPY.US')
                candidate=normalize_eodhd_regular_ohlc_candidate(body,
                    requested_provider_symbol='SPY.US',trade_date=expected['trade_date'])
                value=candidate['ohlc']['close']
            else:
                value=read_eodhd_unadjusted_close(body, provider_symbol=obs['provider_symbol'], previous_session=expected['trade_date'])
            require(Decimal(value)==Decimal(obs[field]))
        return obs[field]
    except Exception:
        raise PolicyHold('RETAINED_PRICE_SOURCE_NOT_ELIGIBLE') from None
