"""Bounded current-session election for a fresh delivery of the existing cron."""
from datetime import datetime, time
import os
from pathlib import Path
import sys

from scripts import ordinary_retained_handoff as H
from scripts import retained_price_only_slots as S
from scripts.collection_universe import daily_universe, load_collection_universe, ticker_effective_at
from scripts.collect_market_data import daily_series_settlement_mature
from scripts.market_data_collectors import load_yaml
from scripts.private_writer_single_request import reserve_ordinary_eod_occurrence
from scripts.retained_price_only_dispatch import ordinary_final_gap_states
from scripts.reviewed_equity_calendar import previous_eligible_eod_session
from scripts.run_private_authority_route import STORE_URL


def scheduled_window_day(now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return None
    local = now.astimezone(H.WINDOW)
    return local.date().isoformat() if time(7, 5) <= local.time() < time(7, 25) else None


def _run_received_at(run, pin, request):
    status, raw = request('GET', f'/repos/{H.COMPUTE}/actions/runs/{run}/attempts/1')
    S.need(status == 200)
    doc = H._json(raw)
    S.need(type(doc['id']) is int and doc['id'] == int(run) and
           type(doc['run_attempt']) is int and doc['run_attempt'] == 1 and
           doc['event'] == 'schedule' and doc['head_branch'] == 'main' and doc['head_sha'] == pin and
           doc['path'] in (H.CALLER, H.CALLER+'@main', H.CALLER+'@refs/heads/main') and
           type(doc['repository']['id']) is int and doc['repository']['id'] == H.COMPUTE_ID and
           doc['repository']['full_name'] == H.COMPUTE)
    refs = [ref for ref in doc['referenced_workflows'] if ref['path'].split('@', 1)[0] == H.COMPUTE+'/'+H.CALLEE]
    S.need(len(refs) == 1 and refs[0]['sha'] == pin)
    raw_stamp = doc['created_at']
    S.need(isinstance(raw_stamp,str) and raw_stamp.endswith('Z'))
    return datetime.fromisoformat(raw_stamp)


def _identity(env, pin):
    return (env.get('ORDINARY_OCCURRENCE_ENABLED') == 'true' and
            env.get('GITHUB_ACTIONS') == 'true' and env.get('GITHUB_REPOSITORY') == H.COMPUTE and
            env.get('GITHUB_EVENT_NAME') == 'schedule' and env.get('GITHUB_REF') == 'refs/heads/main' and
            env.get('GITHUB_RUN_ATTEMPT') == '1' and env.get('BACKUP_EVENT_SCHEDULE') == H.SCHEDULE and
            env.get('GITHUB_WORKFLOW_REF') == H.COMPUTE+'/'+H.CALLER+'@refs/heads/main' and
            env.get('GITHUB_SHA') == pin and S.oid(pin))


def admit(*, store, pin, base, env, clock, request, universe, config, verify_origin):
    """An authenticated wake can serve now; created_at is not cron nominal time."""
    try:
        S.need(_identity(env,pin) and S.oid(base) and bool(H.NUMBER.fullmatch(env['GITHUB_RUN_ID'])))
        now = clock()
        day = scheduled_window_day(now)
        S.need(day is not None and day == env['TRADE_DATE'])
        target = previous_eligible_eod_session(day) if day else None
        S.need(target is not None and daily_series_settlement_mature(trade_date=day, config=config, now_et=now)[0])
        received = _run_received_at(env['GITHUB_RUN_ID'], pin, request)
        S.need(scheduled_window_day(received) == day and received <= now)

        def current():
            return (scheduled_window_day(clock()) == day and verify_origin() is True and
                    S.remote(store,S.MAIN) == base and S.remote(store,S.TAG+base) == base)
        S.need(current() and any(
            ordinary_final_gap_states(store,base,target,universe={symbol:identity}).get(symbol)
                 == 'verified_exact_target_gap' for symbol,identity in universe.items()))
        return reserve_ordinary_eod_occurrence(store,source='schedule',accounting_day=day,
            payload_sha=pin,run_id=env['GITHUB_RUN_ID'],run_attempt=env['GITHUB_RUN_ATTEMPT'],
            clock=clock,authority=current)
    except Exception:
        return 'held'


def main():
    try:
        if len(sys.argv) == 3 and sys.argv[1] == '--check-window':
            return 0 if scheduled_window_day(H._clock()) == sys.argv[2] else 2
        compute, store = Path(__file__).resolve().parents[1], Path.cwd()
        config = load_yaml(compute/'config/market-data-store.yaml')
        policy = config['scheduling']['ordinary_eod_fresh_delivery_v1']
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
        result = admit(store=store,pin=pin,base=base,env=os.environ,clock=H._clock,request=H.request_github,
                       universe=entries,config=config,verify_origin=verified_origin)
        return 0 if result == 'reserved' else 2
    except Exception:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
