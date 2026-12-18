"""Bounded current-session election for a fresh delivery of the existing cron."""
from datetime import datetime, time, timezone
import os
from pathlib import Path
import sys

from scripts import ordinary_retained_handoff as H
from scripts.ordinary_eod_diagnostics import emit_hold
from scripts.ordinary_schedule_clock import is_active_ordinary_utc_alias, is_ordinary_cron
from scripts import retained_price_only_slots as S
from scripts.collection_universe import daily_universe, load_collection_universe, ticker_effective_at
from scripts.collect_market_data import daily_series_settlement_mature
from scripts.market_data_collectors import load_yaml
from scripts import private_writer_single_request as W
from scripts.ordinary_store_snapshot import classify_gap_states, resolve_snapshot, snapshot_is_current
from scripts.private_writer_single_request import reserve_ordinary_eod_occurrence
from scripts.retained_price_only_dispatch import ordinary_final_gap_states
from scripts.reviewed_equity_calendar import previous_eligible_eod_session
from scripts.run_private_authority_route import STORE_URL


def scheduled_window_day(now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return None
    local = now.astimezone(H.WINDOW)
    return local.date().isoformat() if time(7, 5) <= local.time() < time(7, 25) else None


def late_window_day(now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return None
    local = now.astimezone(H.WINDOW)
    return local.date().isoformat() if local.time() >= time(7, 25) else None


def _run_received_at(run, pin, request, *, require_callee=True):
    status, raw = request('GET', f'/repos/{H.COMPUTE}/actions/runs/{run}/attempts/1')
    S.need(status == 200)
    doc = H._json(raw)
    S.need(type(doc['id']) is int and doc['id'] == int(run) and
           type(doc['run_attempt']) is int and doc['run_attempt'] == 1 and
           doc['event'] == 'schedule' and doc['head_branch'] == 'main' and doc['head_sha'] == pin and
           doc['path'] in (H.CALLER, H.CALLER+'@main', H.CALLER+'@refs/heads/main') and
           type(doc['repository']['id']) is int and doc['repository']['id'] == H.COMPUTE_ID and
           doc['repository']['full_name'] == H.COMPUTE)
    if require_callee:
        refs = [ref for ref in doc['referenced_workflows'] if ref['path'].split('@', 1)[0] == H.COMPUTE+'/'+H.CALLEE]
        S.need(len(refs) == 1 and refs[0]['sha'] == pin)
    raw_stamp = doc['created_at']
    S.need(isinstance(raw_stamp,str) and raw_stamp.endswith('Z'))
    return datetime.fromisoformat(raw_stamp)


def _ordinary_run_received_at(env, pin, request):
    received = _run_received_at(env['GITHUB_RUN_ID'], pin, request)
    raw = env['BACKUP_EVENT_SCHEDULE']
    S.need(raw == H.SCHEDULE or is_active_ordinary_utc_alias(raw, received))
    return received


def _identity(env, pin, *, require_occurrence=True):
    return ((not require_occurrence or env.get('ORDINARY_OCCURRENCE_ENABLED') == 'true') and
            env.get('GITHUB_ACTIONS') == 'true' and env.get('GITHUB_REPOSITORY') == H.COMPUTE and
            env.get('GITHUB_EVENT_NAME') == 'schedule' and env.get('GITHUB_REF') == 'refs/heads/main' and
            env.get('GITHUB_RUN_ATTEMPT') == '1' and is_ordinary_cron(env.get('BACKUP_EVENT_SCHEDULE')) and
            env.get('GITHUB_WORKFLOW_REF') == H.COMPUTE+'/'+H.CALLER+'@refs/heads/main' and
            env.get('GITHUB_SHA') == pin and S.oid(pin))


def admit(*, store, pin, base, env, clock, request, universe, config, verify_origin, diagnostic=None):
    """An authenticated wake can serve now; created_at is not cron nominal time."""
    phase = 'identity'
    try:
        S.need(_identity(env,pin) and S.oid(base) and bool(H.NUMBER.fullmatch(env['GITHUB_RUN_ID'])))
        now = clock()
        phase = 'schedule_run_receipt'
        received = _ordinary_run_received_at(env, pin, request)
        phase = 'time_window'
        late = late_window_day(received) is not None
        window_day = late_window_day if late else scheduled_window_day
        day = window_day(now)
        S.need(day is not None and day == env['TRADE_DATE'])
        phase = 'session_policy'
        target = previous_eligible_eod_session(day)
        S.need(target is not None and daily_series_settlement_mature(trade_date=day, config=config, now_et=now)[0])
        phase = 'time_window'
        S.need(window_day(received) == day and received <= now)

        phase = 'store_snapshot'
        snapshot = resolve_snapshot(store,base)
        S.need(snapshot is not None)
        def exact_store():
            return verify_origin() is True and snapshot_is_current(store,snapshot)
        def current():
            return window_day(clock()) == day and exact_store()
        def expiry_authority():
            return (W.choose_ordinary_schedule_boundary(day,clock()) == 'expired_before_request'
                    and exact_store())
        phase = 'current_authority'
        S.need(current())
        phase = 'gap_classification'
        gap=classify_gap_states(ordinary_final_gap_states(store,snapshot.data_commit,target,universe=universe))
        if gap!='needs_data':
            phase = 'current_authority'
            still_current = current()
            if diagnostic is not None and (not still_current or gap == 'held'):
                diagnostic.append('gap_classification' if still_current else phase)
            return gap if still_current else 'held'
        phase = 'reservation'
        reservation = reserve_ordinary_eod_occurrence(store,
            source='schedule_late' if late else 'schedule',accounting_day=day,
            payload_sha=pin,run_id=env['GITHUB_RUN_ID'],run_attempt=env['GITHUB_RUN_ATTEMPT'],
            clock=clock,authority=current,expiry_authority=None if late else expiry_authority)
        if diagnostic is not None and reservation not in ('reserved', 'reserved_for_expiry'):
            diagnostic.append(phase)
        return 'reserved_late' if late and reservation=='reserved' else reservation
    except Exception:
        if diagnostic is not None:
            diagnostic.append(phase)
        return 'held'


def record_boundary(*, store, pin, base, env, clock, request, universe, config, verify_origin, expected):
    """Only the original authenticated schedule process may record its boundary."""
    try:
        S.need(_identity(env,pin) and S.oid(base) and S.oid(expected) and
               bool(H.NUMBER.fullmatch(env['GITHUB_RUN_ID'])))
        day,run = env['TRADE_DATE'],env['GITHUB_RUN_ID']
        received = _ordinary_run_received_at(env,pin,request)
        S.need(scheduled_window_day(received)==day and received<=clock())
        ref = W._request_ref(W._ORDINARY_ROUTE,day,'previous-session',frozenset({W._ORDINARY_ROUTE}))
        S.need(S.remote(store,ref)==expected and
               S.val(store,'rev-list','--parents','-n1',expected).split()==[expected] and
               S.read(store,expected,W._ORDINARY_BOUNDARY_FILE) is None)
        original = S.read(store,expected,'request.json')
        now = clock()
        phase = W.choose_ordinary_schedule_boundary(day,now)
        S.need(phase is not None and daily_series_settlement_mature(trade_date=day,config=config,now_et=now)[0])
        body = W.ordinary_schedule_boundary_bytes(original,accounting_day=day,run_id=run,
                                                   payload_sha=pin,parent=expected,observed=now)
        S.need(body is not None)
        snapshot = resolve_snapshot(store,base)
        S.need(snapshot is not None)
        def exact_authority():
            return verify_origin() is True and snapshot_is_current(store,snapshot)
        def authorize():
            return W.choose_ordinary_schedule_boundary(day,clock())==phase and exact_authority()
        def same_day_after_ack():
            return W.choose_ordinary_schedule_boundary(day,clock()) is not None and exact_authority()
        candidate=S._commit(store,expected,{W._ORDINARY_BOUNDARY_FILE:body})
        if not W.advance_ordinary_claim(store,day,expected,candidate,authority=authorize,
                                        after_ack=same_day_after_ack if phase=='started' else None):
            return 'held'
        return phase
    except Exception:
        return 'held'


def finish_admitted_boundary(options, admission):
    """Acknowledge only an admitted exact original claim, then recheck the window."""
    try:
        day = options['env']['TRADE_DATE']
        if admission=='reserved_late':
            if late_window_day(options['clock']())!=day:
                return 'held'
            store,env = options['store'],options['env']
            ref = W._request_ref(W._ORDINARY_ROUTE,day,'previous-session',frozenset({W._ORDINARY_ROUTE}))
            claim = S.remote(store,ref)
            expected = dict(schema_version=1,identity=dict(route=W._ORDINARY_ROUTE,
                request_day=day,request_id='previous-session'),payload_sha=options['pin'],
                run_id=env['GITHUB_RUN_ID'],ordinary_occurrence=dict(entrypoint='schedule_late',
                target_session=previous_eligible_eod_session(day)))
            snapshot = resolve_snapshot(store,options['base'])
            return ('started_late' if S.oid(claim) and S.read(store,claim,'request.json')==S.encode(expected)
                and snapshot is not None and options['verify_origin']() is True
                and snapshot_is_current(store,snapshot) and late_window_day(options['clock']())==day else 'held')
        if admission not in ('reserved','reserved_for_expiry'):
            return 'held'
        ref = W._request_ref(W._ORDINARY_ROUTE,day,'previous-session',frozenset({W._ORDINARY_ROUTE}))
        expected = S.remote(options['store'],ref)
        if admission == 'reserved_for_expiry':
            S.need(W.choose_ordinary_schedule_boundary(day,options['clock']())=='expired_before_request')
        result=record_boundary(**options,expected=expected)
        if W.choose_ordinary_schedule_boundary(day,options['clock']())=='expired_before_request':
            if result=='started':
                return seal_pre_request_stop(options)
            if result=='held' and S.oid(expected) and S.remote(options['store'],ref)==expected:
                return record_boundary(**options,expected=expected)
        return result
    except Exception:
        return 'held'


def seal_pre_request_stop(options):
    """Called only from the original workflow's explicit pre-request stop."""
    try:
        store,pin,base=options['store'],options['pin'],options['base']
        env,clock=options['env'],options['clock']
        day,run=env['TRADE_DATE'],env['GITHUB_RUN_ID']
        S.need(_identity(env,pin) and S.oid(base) and H.NUMBER.fullmatch(run))
        ref=W._request_ref(W._ORDINARY_ROUTE,day,'previous-session',frozenset({W._ORDINARY_ROUTE}))
        prepared=S.remote(store,ref)
        S.need(S.oid(prepared) and S.read(store,prepared,W._ORDINARY_STOP_FILE) is None)
        original=W._direct_parent(store,prepared)
        now=clock()
        S.need(W.choose_ordinary_schedule_boundary(day,now)=='expired_before_request')
        received=_ordinary_run_received_at(env,pin,options['request'])
        S.need(scheduled_window_day(received)==day and received<=now)
        raw=S.read(store,original,'request.json')
        body=W.ordinary_schedule_boundary_bytes(raw,accounting_day=day,run_id=run,
                                                  payload_sha=pin,parent=original,observed=now)
        S.need(body is not None)
        child=S._commit(store,prepared,{W._ORDINARY_STOP_FILE:body})
        S.need(W.verify_expired_ordinary_claim(store,child,accounting_day=day,run_id=run,
                                              payload_sha=pin,now=now)==original)
        snapshot = resolve_snapshot(store,base)
        S.need(snapshot is not None)
        def current():
            return (W.choose_ordinary_schedule_boundary(day,clock())=='expired_before_request' and
                    options['verify_origin']() is True and snapshot_is_current(store,snapshot))
        return 'expired_before_request' if W.advance_ordinary_claim(
            store,day,prepared,child,authority=current) else 'held'
    except Exception:
        return 'held'


class _PublicClockHold(S.Hold):
    """A fixed, value-free operator diagnostic for the public preflight only."""


def _public_clock_received(run, pin, request):
    def read(method, path):
        try:
            status, raw = request(method, path)
        except Exception:
            raise _PublicClockHold("transport_error") from None
        if status != 200:
            reason = (
                "http_denied" if status in (401, 403) else
                "http_rate_limited" if status == 429 else
                "http_unavailable"
            )
            raise _PublicClockHold(reason)
        return status, raw

    try:
        return _run_received_at(run, pin, read, require_callee=False)
    except _PublicClockHold:
        raise
    except Exception:
        raise _PublicClockHold("invalid_run_envelope") from None


def _utc_alias_can_be_eligible(cron, observed):
    if not isinstance(observed, datetime) or observed.utcoffset() is None:
        raise _PublicClockHold("invalid_clock")
    local = observed.astimezone(H.WINDOW)
    # A qualifying receipt must be on the same New York date, and the alias's
    # 11:05/12:05 UTC slot must map to 07:05 on that date. Its UTC nominal day
    # is therefore that New York date, even if the runner starts after UTC
    # midnight. The probe establishes only that the date could admit this
    # alias; the actual received time and run still require authentication.
    day_end = datetime.combine(local.date(), time.max, tzinfo=timezone.utc)
    return local.time() >= time(7, 5) and is_active_ordinary_utc_alias(cron, day_end)


def verify_utc_clock(env, *, request=H.request_github, now=H._clock):
    pin, run, cron = (env.get(key, '') for key in ('GITHUB_SHA','GITHUB_RUN_ID','BACKUP_EVENT_SCHEDULE'))
    if not (_identity(env, pin) and H.NUMBER.fullmatch(run) and cron != H.SCHEDULE):
        raise _PublicClockHold("invalid_runner_identity")
    if not _utc_alias_can_be_eligible(cron, now()):
        return False
    # Here the reusable workflow hasn't run. Actual admission re-authenticates
    # the first attempt with its exact referenced workflow before any write.
    received = _public_clock_received(run, pin, request)
    observed = now()
    return (received <= observed and received.astimezone(H.WINDOW).date() ==
            observed.astimezone(H.WINDOW).date() and is_active_ordinary_utc_alias(cron, received))


def verify_schedule_clock(env, *, request=H.request_github, now=H._clock):
    # The original transport remains available with the UTC-alias flag off.
    # The existing UTC branch and the private admission are unchanged.
    if env.get('BACKUP_EVENT_SCHEDULE') != H.SCHEDULE:
        return verify_utc_clock(env, request=request, now=now)
    pin, run = env.get('GITHUB_SHA',''), env.get('GITHUB_RUN_ID','')
    if not (_identity(env, pin, require_occurrence=False) and H.NUMBER.fullmatch(run)):
        raise _PublicClockHold("invalid_runner_identity")
    received = _public_clock_received(run, pin, request)
    observed = now()
    window_day = late_window_day if late_window_day(received) is not None else scheduled_window_day
    day = window_day(received)
    return day is not None and day == window_day(observed) and received <= observed


def main():
    phase = 'entrypoint_setup'
    scheduled_admission = not sys.argv[1:]
    try:
        if sys.argv[1:] in (['--verify-utc-clock'], ['--verify-schedule-clock']):
            verify = verify_utc_clock if sys.argv[1] == '--verify-utc-clock' else verify_schedule_clock
            try:
                result = verify(os.environ)
            except _PublicClockHold as exc:
                print(f"ORDINARY_PUBLIC_CLOCK_HOLD: {exc}", file=sys.stderr)
                return 2
            with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='ascii') as output:
                output.write(f"eligible={str(result).lower()}\n")
            return 0
        if len(sys.argv) == 3 and sys.argv[1] in ('--check-window','--check-late-window'):
            if sys.argv[1]=='--check-late-window':
                return 0 if late_window_day(H._clock())==sys.argv[2] else 2
            phase=W.choose_ordinary_schedule_boundary(sys.argv[2],H._clock())
            return {'started':0,'expired_before_request':3}.get(phase,2)
        S.need(sys.argv[1:] in ([],['--seal-pre-request-stop']))
        compute, store = Path(__file__).resolve().parents[1], Path.cwd()
        config = load_yaml(compute/'config/market-data-store.yaml')
        policy = config['collector']['scheduling']['ordinary_eod_fresh_delivery_v1']
        S.need(policy == {'event_authority':'authenticated_run_creation_as_wakeup_not_nominal_occurrence',
                          'starts_et':'07:05','expires_et_exclusive':'07:25',
                          'require_exact_current_store_gap':True})
        pin = os.environ['COMPUTE_SHA']
        base = (Path(os.environ['RUNNER_TEMP'])/'market-data-store-input-sha').read_text().strip()
        universe = load_collection_universe(compute/'config/collection-universe.json')
        # SOXX native admission remains exclusively the existing separate lane.
        entries = {symbol:(asset,ticker_effective_at(universe,symbol)) for symbol,asset in daily_universe(universe)
                   if symbol != 'SOXX'}
        def verified_origin():
            return (S.val(compute,'rev-parse','HEAD') == pin and S.val(store,'rev-parse','HEAD') == base and
                    S.val(store,'remote','get-url','--all','origin') == STORE_URL and
                    S.val(store,'remote','get-url','--push','--all','origin') == STORE_URL)
        options = dict(store=store,pin=pin,base=base,env=os.environ,clock=H._clock,request=H.request_github,
                       universe=entries,config=config,verify_origin=verified_origin)
        if sys.argv[1:] == ['--seal-pre-request-stop']:
            S.need(os.environ.get('SCHEDULED_STOP_BEFORE_REQUEST')=='true')
            return 0 if seal_pre_request_stop(options)=='expired_before_request' else 2
        diagnostic = []
        admission=admit(**options, diagnostic=diagnostic)
        if admission=='already_qualified':
            (Path(os.environ['RUNNER_TEMP'])/'ordinary-eod-already-qualified').write_text('true\n')
            return 0
        phase = 'boundary'
        result=finish_admitted_boundary(options,admission)
        if result not in ('started', 'started_late'):
            emit_hold('schedule', diagnostic[0] if diagnostic else phase, env=os.environ)
        if result=='started_late':
            with (Path(os.environ['RUNNER_TEMP'])/'ordinary-eod-admitted-late').open('x') as marker:
                marker.write('true\n')
        return 0 if result in ('started','started_late') else 2
    except Exception:
        if scheduled_admission:
            emit_hold('schedule', phase, env=os.environ)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
