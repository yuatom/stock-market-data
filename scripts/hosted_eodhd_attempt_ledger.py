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
        scope=hashlib.sha256(b'hosted-eodhd-attempt-v1\0'+slots.encode(target)).hexdigest()
        slot_ref=ATTEMPT_PREFIX+scope
        if slots.remote(store,slot_ref) is not None:
            return 'already_claimed'
        budget_ref=BUDGET_PREFIX+utc_day
        old=slots.remote(store,budget_ref)
        count=0
        if old is not None:
            slots.git(store,'fetch','-q','--no-tags','origin',old)
            value=slots.parse(slots.read(store,old,'ledger.json'))
            if (type(value) is not dict or set(value)!={'schema_version','utc_day','count','last_slot'}
                    or type(value['schema_version']) is not int or value['schema_version']!=1
                    or value['utc_day']!=utc_day or type(value['count']) is not int
                    or not 1<=value['count']<=MAX_DAILY
                    or not re.fullmatch(r'[0-9a-f]{64}',value['last_slot'])):
                return 'budget_unverified'
            count=value['count']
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
                or slots.remote(store,p.slot_ref) is not None or before_push() is not True):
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

    def precheck(self,utc_day,market_day,symbol,included):
        result=prepare(self.store,utc_day,market_day,symbol+'.US',included)
        return self._outcome(result,'eligible')

    def reserve(self,utc_day,market_day,symbol,included):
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
