"""Reserve a private relay request before supplier access. Never touches Store main.

The caller owns GitHub caller, source, Store identity and exclusivity checks.
A received duplicate or an indeterminate Git response is never authorization
to send a provider request, even if readback sees our commit afterward.
"""
from datetime import datetime
import re
from zoneinfo import ZoneInfo
from scripts import retained_price_only_slots as git_store
from scripts.reviewed_equity_calendar import previous_eligible_eod_session

CLAIM_PREFIX = 'refs/heads/collector-request-attempts/v1/'
RELAY_ROUTES = frozenset({'collector-requests', 'maintenance-requests', 'discovery-requests'})

_ORDINARY_ROUTE = 'ordinary-eod-occurrence'
_ET = ZoneInfo('America/New_York')


def request_ref(route, request_day, request_id):
    return _request_ref(route, request_day, request_id, RELAY_ROUTES)


def _request_ref(route, request_day, request_id, allowed_routes):
    if (route not in allowed_routes or not isinstance(request_id,str) or
            not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',request_id)):
        raise ValueError('invalid private one-use request')
    identity=dict(route=route,request_day=git_store.day(request_day),request_id=request_id)
    return CLAIM_PREFIX+git_store.sha(git_store.encode(identity))


def reserve(store, *, route, request_day, request_id, payload_sha, run_id, authority):
    return _reserve(store, route=route, request_day=request_day, request_id=request_id,
                    payload_sha=payload_sha, run_id=run_id, authority=authority,
                    allowed_routes=RELAY_ROUTES)


def reserve_ordinary_eod_occurrence(store, *, source, accounting_day, payload_sha, run_id,
                                    run_attempt, clock, authority):
    """Elect one ordinary EOD owner, before either caller may request data.

    Caller must authenticate the original occurrence date (not just runner time),
    exact workflow/control revision, and private Store origin in its authority
    predicate. The date of execution and target session are checked locally
    from one aware ET clock and the pinned reviewed session calendar. Both
    entrypoints contend on one provider-independent key per ET accounting day.
    The record binds the target, but calendar revisions cannot create a second
    claim for the same accounting day. Only a fresh
    `reserved` result admits this caller; this is not a completion receipt.
    Never delete/steal the claim or retry based on an absent provider log.
    """
    try:
        if source not in ('schedule', 'pre_sibling') or run_attempt != '1':
            return 'not_authorized'
        if not git_store.oid(payload_sha) or payload_sha == git_store.ZERO:
            return 'unverified'
        def same_occurrence():
            now = clock()
            if not isinstance(now, datetime) or now.utcoffset() is None:
                return False
            local = now.astimezone(_ET)
            return local.date().isoformat() == accounting_day and (local.hour, local.minute) >= (7, 5)

        if not same_occurrence():
            return 'not_authorized'
        target = previous_eligible_eod_session(accounting_day)
        if target is None:
            return 'not_authorized'

        def current_authority():
            return authority() is True and same_occurrence()

        result = _reserve(store, route=_ORDINARY_ROUTE, request_day=accounting_day,
                          request_id='previous-session', payload_sha=payload_sha,
                          run_id=run_id, authority=current_authority,
                          allowed_routes=frozenset({_ORDINARY_ROUTE}),
                          ordinary_occurrence={'entrypoint': source, 'target_session': target})
        # A physical push can cross midnight. Keep the claim but do not start
        # provider work after rollover, even when create ACK was observed.
        if result == 'reserved' and not current_authority():
            return 'unverified'
        return result
    except Exception:
        return 'unverified'


def _reserve(store, *, route, request_day, request_id, payload_sha, run_id, authority,
             allowed_routes, ordinary_occurrence=None):
    try:
        if (route not in allowed_routes or not git_store.oid(payload_sha)
                or not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', request_id)
                or not isinstance(run_id, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', run_id)):
            return 'unverified'
        identity = dict(route=route, request_day=git_store.day(request_day), request_id=request_id)
        ref = _request_ref(route,request_day,request_id,allowed_routes)
        if authority() is not True:
            return 'not_authorized'
        if git_store.remote(store, ref) is not None:
            return 'existing'
        record = dict(schema_version=1, identity=identity, payload_sha=payload_sha, run_id=run_id)
        if ordinary_occurrence is not None:
            record['ordinary_occurrence'] = ordinary_occurrence
        data = git_store.encode(record)
        oid = git_store._commit(store, None, {'request.json': data})
        if git_store.read(store, oid, 'request.json') != data or authority() is not True:
            return 'unverified'
        result = git_store.git(store, 'push', '--porcelain', '--atomic',
            '--force-with-lease=' + ref + ':' + git_store.ZERO, 'origin', f'{oid}:{ref}')
        created = [line.split('\t') for line in result.stdout.decode('ascii').splitlines() if '\t' in line]
        if (len(created) == 1 and len(created[0]) == 3 and created[0][0] == '*'
                and created[0][1] == oid + ':' + ref and git_store.remote(store, ref) == oid):
            return 'reserved'
        return 'unverified'
    except Exception:
        return 'unverified'
