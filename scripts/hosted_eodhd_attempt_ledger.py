"""Durable pre-request quota/attempt claim for separately controlled private hosts.

The caller proves the private Store identity and current, included-only EODHD
quota before enabling any request. These two refs never change Store main, its
publication tag, or any market observations. Disputed pushes are never retried.
"""
from dataclasses import dataclass
import hashlib
import re

from scripts import retained_price_only_slots as slots
from scripts.reviewed_equity_calendar import scheduled_close

BUDGET_PREFIX = 'refs/heads/reconciliation-eodhd-budget/v1/'
ATTEMPT_PREFIX = 'refs/heads/reconciliation-eodhd-attempt/v1/'
MAX_DAILY = 4
SYMBOL = re.compile(r'[A-Z0-9][A-Z0-9.-]{0,14}\.US')


@dataclass(frozen=True)
class Reservation:
    budget_ref: str
    slot_ref: str
    previous_budget: str | None
    next_budget: str
    claim: str
    ledger: bytes
    attempt: bytes


def _normalize_scope(target):
    if (type(target) is not dict or set(target)!={'provider','provider_symbol','trade_date','session'}
            or target['provider']!='eodhd_eod' or target['session']!='regular'
            or not SYMBOL.fullmatch(target['provider_symbol']) or scheduled_close(target['trade_date']) is None):
        raise ValueError('invalid scope')
    return hashlib.sha256(b'hosted-eodhd-attempt-v1\0'+slots.encode(target)).hexdigest()


def _parents_and_file(store,oid,path):
    graph=slots.val(store,'rev-list','--parents','-n1',oid).split()
    if len(graph) not in (1,2) or graph[0]!=oid or slots.val(store,'ls-tree','-r','--name-only',oid)!=path:
        raise ValueError('invalid ledger tree')
    return graph[1:],slots.parse(slots.read(store,oid,path))


def _ledger_head(store,oid,day):
    parents,value=_parents_and_file(store,oid,'ledger.json')
    if (type(value) is not dict or set(value)!={'schema_version','utc_day','count','last_slot'}
            or type(value['schema_version']) is not int or value['schema_version']!=1
            or value['utc_day']!=day or type(value['count']) is not int
            or not 1<=value['count']<=MAX_DAILY
            or not re.fullmatch(r'[0-9a-f]{64}',value['last_slot'])
            or bool(parents)!=(value['count']>1)):
        raise ValueError('invalid ledger sequence')
    return (parents[0] if parents else None),value


def _validated_attempt(store,oid,day,scope):
    parents,claim=_parents_and_file(store,oid,'claim.json')
    if (parents or type(claim) is not dict
            or set(claim)!={'schema_version','scope','accounting_day_utc','target'}
            or type(claim['schema_version']) is not int or claim['schema_version']!=1
            or claim['accounting_day_utc']!=day or claim['scope']!=scope
            or _normalize_scope(claim['target'])!=scope or claim['target']['trade_date']>=day):
        raise ValueError('invalid claimed scope')
    return claim


def _verified_count(store,head,day):
    if head is None:
        return 0
    slots.git(store,'fetch','-q','--no-tags','origin',head)
    expected=None
    seen=set()
    for _ in range(MAX_DAILY):
        head,value=_ledger_head(store,head,day)
        n,scope=value['count'],value['last_slot']
        if expected is None:
            expected=n
        if n!=expected-len(seen) or scope in seen:
            raise ValueError('ledger count is not contiguous')
        oid=slots.remote(store,ATTEMPT_PREFIX+scope)
        if oid is None:
            raise ValueError('ledger missing durable claim')
        slots.git(store,'fetch','-q','--no-tags','origin',oid)
        _validated_attempt(store,oid,day,scope)
        if slots.remote(store,ATTEMPT_PREFIX+scope)!=oid:
            raise ValueError('ledger claim changed')
        seen.add(scope)
        if head is None:
            return expected
    raise ValueError('ledger exceeds bound')


def prepare(store, utc_day, market_day, provider_symbol, included_remaining):
    """Prepare from private refs. Does not push, debit, read keys or call EODHD."""
    try:
        if (not SYMBOL.fullmatch(provider_symbol) or slots.day(utc_day)<=slots.day(market_day)
                or scheduled_close(market_day) is None):
            return 'scope_unavailable'
        if type(included_remaining) is not int or included_remaining < 0:
            return 'budget_unavailable'
        target=dict(provider='eodhd_eod',provider_symbol=provider_symbol,
                    trade_date=market_day,session='regular')
        scope=_normalize_scope(target)
        slot_ref=ATTEMPT_PREFIX+scope
        if slots.remote(store,slot_ref) is not None:
            return 'already_claimed'
        budget_ref=BUDGET_PREFIX+utc_day
        old=slots.remote(store,budget_ref)
        try:
            count=_verified_count(store,old,utc_day)
        except Exception:
            return 'budget_unverified'
        if count>=min(MAX_DAILY,included_remaining):
            return 'budget_unavailable'
        # Differing attempts must create differing objects even in the same
        # second. Otherwise a stale push could see the shared next count as a
        # Git no-op and still create a second symbol claim in an atomic push.
        ledger=slots.encode(dict(schema_version=1,utc_day=utc_day,count=count+1,last_slot=scope))
        attempt=slots.encode(dict(schema_version=1,scope=scope,accounting_day_utc=utc_day,target=target))
        next_budget=slots._commit(store,old,{'ledger.json':ledger})
        claim=slots._commit(store,None,{'claim.json':attempt})
        return Reservation(budget_ref,slot_ref,old,next_budget,claim,ledger,attempt)
    except Exception:
        return 'state_unverified'


def confirm_reservation(store, reservation, *, before_push):
    """Grant one request only for a newly confirmed atomic change."""
    try:
        p=reservation
        if (not isinstance(p,Reservation)
                or not re.fullmatch(re.escape(BUDGET_PREFIX)+r'\d{4}-\d{2}-\d{2}',p.budget_ref)
                or not re.fullmatch(re.escape(ATTEMPT_PREFIX)+r'[0-9a-f]{64}',p.slot_ref)
                or not slots.oid(p.next_budget) or not slots.oid(p.claim)
                or p.previous_budget is not None and not slots.oid(p.previous_budget)
                or slots.val(store,'rev-list','--parents','-n1',p.next_budget).split()
                    != ([p.next_budget,p.previous_budget] if p.previous_budget else [p.next_budget])
                or slots.val(store,'rev-list','--parents','-n1',p.claim).split()!=[p.claim]
                or slots.read(store,p.next_budget,'ledger.json')!=p.ledger
                or slots.read(store,p.claim,'claim.json')!=p.attempt
                or slots.remote(store,p.budget_ref)!=p.previous_budget
                or slots.remote(store,p.slot_ref) is not None):
            return False
        day=p.budget_ref[len(BUDGET_PREFIX):]
        expected_scope=p.slot_ref[len(ATTEMPT_PREFIX):]
        parent,ledger=_ledger_head(store,p.next_budget,slots.day(day))
        _validated_attempt(store,p.claim,day,expected_scope)
        if (parent!=p.previous_budget or ledger['last_slot']!=expected_scope
                or ledger['count']!=_verified_count(store,p.previous_budget,day)+1
                or before_push() is not True):
            return False
        output=slots.git(store,'push','--porcelain','--atomic',
            f'--force-with-lease={p.budget_ref}:{p.previous_budget or slots.ZERO}',
            f'--force-with-lease={p.slot_ref}:{slots.ZERO}',
            'origin',f'{p.next_budget}:{p.budget_ref}',f'{p.claim}:{p.slot_ref}').stdout
        expected={p.slot_ref:'*',p.budget_ref:' ' if p.previous_budget else '*'}
        statuses={}
        for line in output.decode('ascii').splitlines():
            if '\t' not in line:
                continue
            flag,entry,_=line.split('\t')
            ref=entry.split(':',1)[1]
            if ref not in expected or ref in statuses:
                return False
            statuses[ref]=flag
        return (statuses==expected and slots.remote(store,p.budget_ref)==p.next_budget
                and slots.remote(store,p.slot_ref)==p.claim)
    except Exception:
        return False


class HostedLedger:
    """Adapter for the private intake; owner and no-fee checks come from the caller."""
    def __init__(self,store,*,before_push):
        self.store=store
        self.before_push=before_push
        self.pending={}

    def precheck(self,utc_day,market_day,symbol,included):
        result=prepare(self.store,utc_day,market_day,symbol+'.US',included)
        if isinstance(result,Reservation):
            self.pending={(utc_day,market_day,symbol,included):result}
        return self._outcome(result,'eligible')

    def reserve(self,utc_day,market_day,symbol,included):
        result=self.pending.pop((utc_day,market_day,symbol,included),None)
        if result is None:
            result=prepare(self.store,utc_day,market_day,symbol+'.US',included)
        if not isinstance(result,Reservation):
            return self._outcome(result,'eligible')
        return ('reserved' if confirm_reservation(self.store,result,before_push=self.before_push)
                else 'reservation_unconfirmed')

    @staticmethod
    def _outcome(result,ready):
        if isinstance(result,Reservation):
            return ready
        return {'already_claimed':'already_attempted','budget_unavailable':'included_budget_unavailable'}.get(
            result,'local_state_unavailable')
