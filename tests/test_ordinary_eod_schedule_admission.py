"""Exercise the 07:05 delivery-on-receipt gate in real isolated Git."""
from datetime import datetime
import json
from pathlib import Path

import pytest
import yaml

from scripts import ordinary_retained_handoff as H
from scripts import market_data_store as M
from scripts import retained_price_only_slots as S
from test_ordinary_eod_occurrence import refs, repos


RUN = '902'
DAY = '2026-11-30'
PIN = 'a' * 40


def scenario(tmp_path, repos, *, current='12:11:00', gap=True, created='12:05:50',
             origin_event='schedule', proof_pin=PIN, receive_day=DAY):
    origin, store, _ = repos
    root = store / S.ROOT
    first = dict(trade_date='2026-11-25' if gap else '2026-11-27', open=10,high=12,low=9,close=11,volume=5)
    M.append_daily_bars(root,provider='twelve_data_basic',symbol='IWM',asset_class='etf',
                        series_semantics='daily_regular_ohlcv',bars=[first])
    S.val(store,'add','.');S.val(store,'commit','-qm','synthetic primary')
    base = S.val(store,'rev-parse','HEAD')
    S.val(store,'push','-q','origin','main',base+':'+S.TAG+base)
    publisher = dict(id=int(RUN),run_attempt=1,head_branch='main',head_sha=proof_pin,
                     event=origin_event,path=H.CALLER,created_at=receive_day+'T'+created+'Z',
                     repository=dict(id=H.COMPUTE_ID,full_name=H.COMPUTE),
                     referenced_workflows=[dict(path=H.COMPUTE+'/'+H.CALLEE+'@main',sha=PIN)])
    def request(method,path):
        assert method=='GET' and path.endswith('/'+RUN+'/attempts/1')
        return 200,json.dumps(publisher).encode()
    env=dict(GITHUB_ACTIONS='true',GITHUB_REPOSITORY=H.COMPUTE,GITHUB_EVENT_NAME='schedule',
             GITHUB_REF='refs/heads/main',GITHUB_RUN_ATTEMPT='1',GITHUB_RUN_ID=RUN,
             GITHUB_WORKFLOW_REF=H.COMPUTE+'/'+H.CALLER+'@refs/heads/main',
             GITHUB_SHA=PIN,BACKUP_EVENT_SCHEDULE=H.SCHEDULE,
             ORDINARY_OCCURRENCE_ENABLED='true',TRADE_DATE=DAY)
    clock=lambda: datetime.fromisoformat(DAY+'T'+current+'+00:00')
    config={'collector':{'twelve_data_daily':{'settlement_maturity':{'minimum_next_day_et':'07:00'}}}}
    return dict(store=store, pin=PIN, base=base, env=env, clock=clock, request=request,
                universe={'IWM':('etf',None)}, config=config,
                verify_origin=lambda: True)


def test_fresh_0705_receipt_claims_verified_gap_without_nominal_attribution(tmp_path,repos):
    from scripts.ordinary_eod_schedule_admission import admit
    origin, _, _ = repos
    args=scenario(tmp_path,repos)
    old=refs(origin)
    assert admit(**args)=='reserved'
    assert len(refs(origin))==len(old)+1
    assert admit(**args)=='existing'


@pytest.mark.parametrize('change',[
    {'created':'12:04:59'}, {'created':'12:25:00','current':'12:25:10'}, {'current':'12:25:00'},
    {'receive_day':'2026-11-27'}, {'origin_event':'push'}, {'proof_pin':'d'*40}, {'gap':False},
])
def test_unproven_delivery_window_or_gap_never_reserves(tmp_path,repos,change):
    from scripts.ordinary_eod_schedule_admission import admit
    origin, _, _ = repos
    args=scenario(tmp_path,repos,**change)
    before=refs(origin)
    assert admit(**args)=='held'
    assert refs(origin)==before


def test_scheduled_wiring_precedes_provider_and_does_not_gate_premarket():
    file=Path(__file__).resolve().parents[1]/'.github/workflows/market-data-collector-runtime.yml'
    source=yaml.safe_load(file.read_bytes())
    steps={s['name']:s for s in source['jobs']['collect']['steps']}
    claim=steps['Claim the current ordinary EOD occurrence before requests']
    assert 'continue-on-error' not in claim
    assert all(x in claim['if'] for x in ("github.event_name == 'schedule'",'previous_session_eod',
        "inputs.schedule == '5 7 * * 1-5'","steps.invocation.outputs.native_basis_only != 'true'"))
    assert list(steps).index(claim['name']) < list(steps).index('Collect qualified facts into private Store checkout')
    assert 'quiet_private_store.py' in claim['run'] and 'ordinary_eod_schedule_admission.py' in claim['run']
    assert not any('TWELVE' in k or 'EODHD' in k for k in claim['env'])
