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
    {'created':'12:04:59'}, {'current':'12:25:00'},
    {'receive_day':'2026-11-27'}, {'origin_event':'push'}, {'proof_pin':'d'*40},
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


def test_actual_late_schedule_can_fill_gap_with_no_prior_claim(tmp_path,repos):
    from scripts import ordinary_eod_schedule_admission as A
    from scripts import private_writer_single_request as W
    args=scenario(tmp_path,repos,current='20:27:01',created='20:26:32',
                  receive_day='2026-12-01')
    # The historical hosted run arrived 01:26 UTC / 20:26 in New York on Nov 30.
    args['clock']=lambda: datetime.fromisoformat('2026-12-01T01:27:01+00:00')
    proof=dict(id=int(RUN),run_attempt=1,head_branch='main',head_sha=PIN,
         event='schedule',path=H.CALLER,created_at='2026-12-01T01:26:32Z',
         repository=dict(id=H.COMPUTE_ID,full_name=H.COMPUTE),
         referenced_workflows=[dict(path=H.COMPUTE+'/'+H.CALLEE+'@main',sha=PIN)])
    args['request']=lambda method,path: (200,S.encode(proof))
    result=A.admit(**args)
    assert result=='reserved_late'
    assert A.finish_admitted_boundary(args,result)=='started_late'
    branch=W._request_ref(W._ORDINARY_ROUTE,DAY,'previous-session',frozenset({W._ORDINARY_ROUTE}))
    claim=S.remote(args['store'],branch)
    assert S.parse(S.read(args['store'],claim,'request.json'))['ordinary_occurrence']=={
        'entrypoint':'schedule_late','target_session':'2026-11-27'}
    assert A.admit(**args)=='existing'
    assert W.verify_expired_ordinary_claim(args['store'],claim,accounting_day=DAY,run_id=RUN,payload_sha=PIN,now=args['clock']()) is None
    args['clock']=lambda: datetime.fromisoformat('2026-12-01T05:00:00+00:00')
    assert A.finish_admitted_boundary(args,result)=='held'


def test_late_schedule_does_not_steal_existing_pre_claim(tmp_path,repos):
    from scripts import ordinary_eod_schedule_admission as A
    from scripts import private_writer_single_request as W
    args=scenario(tmp_path,repos,current='12:27:10',created='12:26:32')
    assert W.reserve_ordinary_eod_occurrence(args['store'],source='pre_sibling',
        accounting_day=DAY,payload_sha='b'*40,run_id='903',run_attempt='1',
        clock=args['clock'],authority=lambda:True)=='reserved'
    assert A.admit(**args)=='existing'
    assert A.finish_admitted_boundary(args,'existing')=='held'


def test_active_utc_schedule_uses_same_persistent_claim_as_legacy(tmp_path, repos):
    from scripts.ordinary_eod_schedule_admission import admit
    args = scenario(tmp_path, repos)
    args["env"]["BACKUP_EVENT_SCHEDULE"] = "5 12 * * 1-5"
    assert admit(**args) == "reserved"
    args["env"]["BACKUP_EVENT_SCHEDULE"] = H.SCHEDULE
    assert admit(**args) == "existing"


@pytest.mark.parametrize("schedule,created", [
    ("5 11 * * 1-5", "12:08:00"),
    ("5 12 * * 1-5", "10:23:31"),
    ("5 11 * * *", "12:07:00"),
])
def test_inactive_or_early_alias_does_not_touch_store_claim(tmp_path, repos, schedule, created):
    from scripts.ordinary_eod_schedule_admission import admit
    origin, _, _ = repos
    args = scenario(tmp_path, repos, created=created)
    before = refs(origin)
    args["env"]["BACKUP_EVENT_SCHEDULE"] = schedule
    assert admit(**args) == "held"
    assert refs(origin) == before


def test_public_clock_preflight_accepts_envelope_before_reusable_workflow_exists(tmp_path, repos):
    from scripts.ordinary_eod_schedule_admission import verify_utc_clock
    args = scenario(tmp_path, repos)
    env = args["env"]
    env["BACKUP_EVENT_SCHEDULE"] = "5 12 * * 1-5"
    def before_child(method, path):
        status, value = args["request"](method, path)
        doc = json.loads(value)
        del doc["referenced_workflows"]
        return status, json.dumps(doc).encode()
    assert verify_utc_clock(env, request=before_child, now=args["clock"]) is True
    env["BACKUP_EVENT_SCHEDULE"] = "5 11 * * 1-5"
    assert verify_utc_clock(env, request=before_child, now=args["clock"]) is False
    env["BACKUP_EVENT_SCHEDULE"] = "5 12 * * 1-5"
    assert verify_utc_clock(env, request=before_child,
        now=lambda: datetime.fromisoformat('2026-12-01T12:08:00+00:00')) is False


def test_public_clock_requires_first_exact_schedule(tmp_path, repos):
    from scripts.ordinary_eod_schedule_admission import verify_utc_clock
    args = scenario(tmp_path, repos, proof_pin="b" * 40)
    args["env"]["BACKUP_EVENT_SCHEDULE"] = "5 12 * * 1-5"
    with pytest.raises(S.Hold):
        verify_utc_clock(args["env"], request=args["request"], now=args["clock"])


@pytest.mark.parametrize("flag", ["true", "false"])
@pytest.mark.parametrize("created,current,expected", [
    ("05:31:03", "12:11:00", False),  # early delivery does not become a valid wake later
    ("12:05:00", "12:11:00", True),
    ("12:24:59", "12:25:00", False),  # no reclassification by runner time
    ("12:25:00", "12:25:01", True),
    ("12:25:00", "12:24:59", False),
])
def test_public_legacy_clock_preserves_07_05_and_late_authority(tmp_path, repos, flag, created, current, expected):
    from scripts.ordinary_eod_schedule_admission import verify_schedule_clock
    args = scenario(tmp_path, repos, created=created, current=current)
    args["env"]["ORDINARY_OCCURRENCE_ENABLED"] = flag
    assert verify_schedule_clock(args["env"], request=args["request"], now=args["clock"]) is expected


def test_public_schedule_clock_does_not_enable_utc_alias_with_flag_off(tmp_path, repos):
    from scripts.ordinary_eod_schedule_admission import verify_schedule_clock
    args = scenario(tmp_path, repos)
    args["env"].update(BACKUP_EVENT_SCHEDULE="5 12 * * 1-5", ORDINARY_OCCURRENCE_ENABLED="false")
    with pytest.raises(S.Hold):
        verify_schedule_clock(args["env"], request=args["request"], now=args["clock"])


@pytest.mark.parametrize("cron,observed", [
    ("5 11 * * 1-5","2026-12-12T04:07:00Z"),  # Saturday UTC with Friday NY and an inactive alias
    ("5 11 * * 1-5","2026-12-12T17:07:00Z"),  # Saturday in both
    ("5 11 * * 1-5","2026-12-14T12:11:00Z"),  # winter's inactive alias
    ("5 12 * * 1-5","2026-07-13T12:11:00Z"),  # summer's inactive alias
    ("5 12 * * 1-5","2026-12-14T12:04:59Z"),  # active alias before any admissible run
])
def test_provably_ineligible_utc_alias_needs_no_public_api(tmp_path,repos,cron,observed):
    from scripts.ordinary_eod_schedule_admission import verify_utc_clock
    env=scenario(tmp_path,repos)["env"] | {"BACKUP_EVENT_SCHEDULE":cron}
    def unavailable(*args):
        pytest.fail("a proven ineligible wake should not fetch the public run")
    assert verify_utc_clock(env,request=unavailable,now=lambda:datetime.fromisoformat(observed)) is False


def test_active_friday_alias_still_authenticates_after_utc_rollover(tmp_path,repos):
    from scripts.ordinary_eod_schedule_admission import verify_utc_clock
    args=scenario(tmp_path,repos)
    env=args["env"] | {"BACKUP_EVENT_SCHEDULE":"5 12 * * 1-5"}
    def receipt(*req):
        status,raw=args["request"](*req)
        return status,json.dumps(json.loads(raw)|{"created_at":"2026-12-11T12:05:00Z"}).encode()
    assert verify_utc_clock(env,request=receipt,now=lambda:datetime.fromisoformat("2026-12-12T01:00:00Z")) is True


@pytest.mark.parametrize("http,reason", [(403,"http_denied"),(429,"http_rate_limited"),(500,"http_unavailable")])
def test_public_clock_cli_separates_api_failure_without_leaking_payload(tmp_path,repos,monkeypatch,capsys,http,reason):
    from scripts import ordinary_eod_schedule_admission as admission
    args=scenario(tmp_path,repos)
    env=args["env"] | {"BACKUP_EVENT_SCHEDULE":"5 12 * * 1-5", "GITHUB_OUTPUT":str(tmp_path/"output")}
    monkeypatch.setattr(admission.sys,"argv",["unused","--verify-schedule-clock"])
    monkeypatch.setattr(admission.os,"environ",env)
    verify=admission.verify_schedule_clock
    monkeypatch.setattr(admission,"verify_schedule_clock",lambda e:verify(
        e,request=lambda *_:(http,b"PRIVATE_MARKER"),now=args["clock"]))
    assert admission.main()==2
    captured=capsys.readouterr()
    assert not captured.out and captured.err.strip()=="ORDINARY_PUBLIC_CLOCK_HOLD: "+reason
    assert not (tmp_path/"output").exists()


def test_workflow_entrypoint_loads_actual_store_policy_before_admission(tmp_path, monkeypatch):
    from scripts import ordinary_eod_schedule_admission as admission

    monkeypatch.setattr('sys.argv', [str(Path(admission.__file__))])
    monkeypatch.setenv('COMPUTE_SHA', PIN)
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    (tmp_path / 'market-data-store-input-sha').write_text('b' * 40 + '\n')
    monkeypatch.chdir(tmp_path)

    def already_qualified(**kwargs):
        assert kwargs['pin'] == PIN
        assert kwargs['base'] == 'b' * 40
        assert kwargs['universe'] and 'SOXX' not in kwargs['universe']
        return 'already_qualified'

    monkeypatch.setattr(admission, 'admit', already_qualified)
    assert admission.main() == 0
    assert (tmp_path / 'ordinary-eod-already-qualified').read_text() == 'true\n'
