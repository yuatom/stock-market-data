"""Reserve a private relay request before supplier access. Never touches Store main.

The caller owns GitHub caller, source, Store identity and exclusivity checks.
A received duplicate or an indeterminate Git response is never authorization
to send a provider request, even if readback sees our commit afterward.
"""
from datetime import datetime, time, timezone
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
                                    run_attempt, clock, authority, expiry_authority=None):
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
        if source not in ('schedule', 'schedule_late', 'pre_sibling') or run_attempt != '1':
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
            # Only a confirmed create owned by this exact schedule can later
            # record expiry. It is not permission to call the provider.
            if (source == 'schedule' and same_occurrence() and expiry_authority is not None
                    and expiry_authority() is True):
                return 'reserved_for_expiry'
            return 'unverified'
        return result
    except Exception:
        return 'unverified'


def choose_ordinary_schedule_boundary(accounting_day, now):
    """This status is eligible only for the original authenticated caller."""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return None
    local = now.astimezone(_ET)
    if local.date().isoformat() != accounting_day or local.time() < time(7, 5):
        return None
    return 'started' if local.time() < time(7, 25) else 'expired_before_request'


def ordinary_schedule_boundary_bytes(raw, *, accounting_day, run_id, payload_sha, parent, observed):
    """Bind a schedule-boundary decision to one exact known original claim."""
    try:
        if (not all(git_store.oid(v) and v != git_store.ZERO for v in (payload_sha, parent))
                or not isinstance(run_id, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', run_id)):
            return None
        target = previous_eligible_eod_session(accounting_day)
        phase = choose_ordinary_schedule_boundary(accounting_day, observed)
        if target is None or phase is None:
            return None
        identity = dict(route=_ORDINARY_ROUTE, request_day=accounting_day, request_id='previous-session')
        expected = dict(schema_version=1, identity=identity, payload_sha=payload_sha, run_id=run_id,
                        ordinary_occurrence=dict(entrypoint='schedule', target_session=target))
        if raw != git_store.encode(expected):
            return None
        checked = observed.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        return git_store.encode(dict(schema_version=1, phase=phase, original_claim=parent,
                                     original_request_blob=git_store.blob(raw), checked_at_utc=checked))
    except Exception:
        return None


_ORDINARY_BOUNDARY_FILE = 'ordinary-eod-boundary.json'
_ORDINARY_STOP_FILE = 'ordinary-eod-pre-request-stop.json'


def _direct_parent(store, child):
    chain = git_store.val(store, 'rev-list', '--parents', '-n1', child).split()
    git_store.need(len(chain)==2 and chain[0]==child and git_store.oid(chain[1]))
    return chain[1]


def _only_added(store, parent, child, name):
    return git_store.val(store, 'diff-tree', '--no-commit-id', '-r', '--no-renames',
                         '--name-status', parent, child) == 'A\t' + name


def read_ordinary_expiry_record(store, expiry):
    name = (_ORDINARY_STOP_FILE if git_store.read(store,expiry,_ORDINARY_STOP_FILE) is not None
            else _ORDINARY_BOUNDARY_FILE)
    return name, git_store.read(store,expiry,name)


def verify_expired_ordinary_claim(store, expiry, *, accounting_day, run_id, payload_sha, now):
    """Verify the durable shape and cutoff; caller authenticates the original run."""
    try:
        if (not git_store.oid(expiry) or
                choose_ordinary_schedule_boundary(accounting_day, now) != 'expired_before_request'):
            return None
        parent = _direct_parent(store,expiry)
        name,body=read_ordinary_expiry_record(store,expiry)
        git_store.need(_only_added(store,parent,expiry,name))
        proof=git_store.parse(body)
        git_store.need(proof['phase']=='expired_before_request')
        observed=git_store.stamp(proof['checked_at_utc'])
        git_store.need(observed<=now)
        original=parent if name==_ORDINARY_BOUNDARY_FILE else _direct_parent(store,parent)
        git_store.need(git_store.val(store,'rev-list','--parents','-n1',original).split()==[original])
        raw=git_store.read(store,original,'request.json')
        def expected_at(value):
            return ordinary_schedule_boundary_bytes(raw,accounting_day=accounting_day,run_id=run_id,
                                                   payload_sha=payload_sha,parent=original,observed=value)
        git_store.need(body==expected_at(observed))
        if name==_ORDINARY_STOP_FILE:
            git_store.need(_only_added(store,original,parent,_ORDINARY_BOUNDARY_FILE))
            launch=git_store.read(store,parent,_ORDINARY_BOUNDARY_FILE)
            prepared=git_store.parse(launch)
            start=git_store.stamp(prepared['checked_at_utc'])
            git_store.need(prepared['phase']=='started' and start<=observed and launch==expected_at(start))
        return original
    except Exception:
        return None


def advance_ordinary_claim(store, accounting_day, expected, candidate, *, authority, after_ack=None):
    """Advance only the ordinary occurrence ref; require a fresh push ACK.

    Caller validates the allowed transition and authenticates the exact runtime,
    dates and Store. This transport does not grant provider access on its own.
    """
    try:
        if not all(git_store.oid(v) and v != git_store.ZERO for v in (expected, candidate)):
            return False
        ref = _request_ref(_ORDINARY_ROUTE, accounting_day, 'previous-session',
                           frozenset({_ORDINARY_ROUTE}))
        if (authority() is not True or git_store.remote(store, ref) != expected or
                git_store.val(store, 'rev-list', '--parents', '-n1', candidate).split()
                != [candidate, expected] or authority() is not True):
            return False
        result = git_store.git(store, 'push', '--porcelain', '--atomic',
                               '--force-with-lease=' + ref + ':' + expected,
                               'origin', f'{candidate}:{ref}', allow_fail=True)
        if result.returncode != 0:
            return False
        updates = [line.split('\t') for line in result.stdout.decode('ascii').splitlines() if '\t' in line]
        return (len(updates) == 1 and len(updates[0]) == 3 and updates[0][0] == ' ' and
                updates[0][1] == candidate + ':' + ref and
                git_store.remote(store, ref) == candidate and
                (authority if after_ack is None else after_ack)() is True)
    except Exception:
        return False


def take_expired_ordinary_claim(store, expiry, *, accounting_day, previous_run_id, previous_payload_sha,
                               new_run_id, new_payload_sha, now, verify_original, authority):
    """Only a new PRE occurrence may advance a proven pre-request expiry."""
    try:
        if (not isinstance(new_run_id, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', new_run_id)
                or new_run_id == previous_run_id or not git_store.oid(new_payload_sha)
                or new_payload_sha == git_store.ZERO or authority() is not True
                or verify_original() is not True):
            return 'held'
        original = verify_expired_ordinary_claim(store, expiry, accounting_day=accounting_day,
            run_id=previous_run_id, payload_sha=previous_payload_sha, now=now)
        if original is None:
            return 'held'
        target = previous_eligible_eod_session(accounting_day)
        identity = dict(route=_ORDINARY_ROUTE, request_day=accounting_day, request_id='previous-session')
        request = dict(schema_version=1, identity=identity, payload_sha=new_payload_sha, run_id=new_run_id,
                       ordinary_occurrence=dict(entrypoint='pre_sibling', target_session=target))
        new = git_store._commit(store, expiry, {'request.json': git_store.encode(request)})
        return 'reserved' if advance_ordinary_claim(store, accounting_day, expiry, new, authority=authority) else 'held'
    except Exception:
        return 'held'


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
