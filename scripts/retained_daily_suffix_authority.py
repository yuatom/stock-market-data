"""Validate the scope of an owner-requested provider-free native replay.

The hosted caller must independently authenticate its GitHub event, Store
repository and pinned receipt ref. The validator issues no write authority.
"""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
from zoneinfo import ZoneInfo
import re

from scripts import retained_price_only_slots as store

OPERATION = 'retained_native_daily_suffix'
KIND = 'retained_native_daily_suffix_v1'
DOMAIN = b'RETAINED-NATIVE-DAILY-SUFFIX-V1\0'
WORKFLOW = '.github/workflows/reconcile-retained-daily.yml'
REPOSITORY = 'yuatom/stock-market-data'
REPOSITORY_ID = 1335059162
WORKFLOW_ID = 414028934
STORE_ID = 1335101677
OWNER = ('yuatom', 10399225)
ET = ZoneInfo("America/New_York")


def need(value):
    if not value:
        raise ValueError('RETAINED_NATIVE_SUFFIX_AUTHORITY_HOLD')


def token(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) and value != '0' * 64


def _actor(doc):
    return type(doc.get('id')) is int and (doc.get('login'), doc['id']) == OWNER


def runner_scope(env, run, ref_head, sha):
    """Metadata from the isolated workflow and an authenticated run GET only."""
    required = {'GITHUB_ACTIONS':'true', 'GITHUB_EVENT_NAME':'workflow_dispatch',
        'GITHUB_REPOSITORY':REPOSITORY, 'GITHUB_REPOSITORY_ID':str(REPOSITORY_ID),
        'GITHUB_ACTOR':OWNER[0], 'GITHUB_ACTOR_ID':str(OWNER[1]), 'GITHUB_TRIGGERING_ACTOR':OWNER[0],
        'GITHUB_REF':'refs/heads/main', 'GITHUB_WORKFLOW_REF':f'{REPOSITORY}/{WORKFLOW}@refs/heads/main',
        'GITHUB_RUN_ATTEMPT':'1', 'GITHUB_SHA':sha, 'GITHUB_WORKFLOW_SHA':sha}
    need(store.oid(sha) and ref_head == sha and all(env.get(k) == v for k,v in required.items()))
    rid = env.get('GITHUB_RUN_ID')
    need(isinstance(rid,str) and re.fullmatch('[1-9][0-9]{0,19}',rid))
    need(type(run.get('id')) is int and run['id'] == int(rid) and type(run.get('run_attempt')) is int and run['run_attempt']==1)
    need(run.get('event')=='workflow_dispatch' and run.get('head_branch')=='main' and run.get('head_sha')==sha and
         run.get('workflow_id')==WORKFLOW_ID and run.get('path') in {WORKFLOW, WORKFLOW+'@refs/heads/main'} and
         run.get('status')=='in_progress' and all(_actor(run[k]) for k in ('actor','triggering_actor')))
    need(all(run[k].get('id')==REPOSITORY_ID and run[k].get('full_name')==REPOSITORY and
             run[k].get('fork') is False for k in ('head_repository','repository')))
    return rid


def bound_scope(raw, commitment, *, compute, current_store, current_time):
    need(type(raw) is bytes and 0 < len(raw) <= 8192 and token(commitment) and
         compare_digest(sha256(DOMAIN+raw).hexdigest(),commitment))
    d=store.parse(raw)
    need(type(d) is dict and set(d)=={'schema','kind','compute','store_repository_id','store_base',
         'valid_from','valid_until','nonce','source','targets'})
    need(type(d['schema']) is int and d['schema']==1 and d['kind']==KIND and
         store.oid(compute) and d['compute']==compute and type(d['store_repository_id']) is int and
         d['store_repository_id']==STORE_ID and store.oid(current_store) and d['store_base']==current_store and token(d['nonce']))
    def stamp(v):
        need(isinstance(v,str) and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ',v))
        return datetime.fromisoformat(v)
    start,end = stamp(d['valid_from']),stamp(d['valid_until'])
    need(current_time.utcoffset() is not None and start <= current_time <= end and
         timedelta(0) < end-start <= timedelta(hours=6))
    source=d['source']
    need(type(source) is dict and set(source)=={'accounting_day','private_store','compute','origin_control','source_run','sibling_run'})
    day=date.fromisoformat(source['accounting_day'])
    need(day.isoformat()==source['accounting_day'] and day <= current_time.astimezone(ET).date())
    need(all(store.oid(source[k]) for k in ('private_store','compute','origin_control')) and
         all(type(source[k]) is int and 0<source[k]<10**20 for k in ('source_run','sibling_run')) and
         source['source_run']!=source['sibling_run'])
    targets=d['targets']
    need(type(targets) is list and 1<=len(targets)<=2)
    previous=''
    for t in targets:
        need(type(t) is dict and set(t)=={'symbol','index_blob','dates'} and
             isinstance(t['symbol'],str) and re.fullmatch('[A-Z][A-Z0-9.]{0,14}',t['symbol']) and
             previous<t['symbol'] and store.oid(t['index_blob']) and type(t['dates']) is list and
             1<=len(t['dates'])<=3)
        dates=[date.fromisoformat(v) for v in t['dates']]
        need([v.isoformat() for v in dates]==t['dates'] and dates==sorted(set(dates)) and dates[-1]<day)
        previous=t['symbol']
    return d
