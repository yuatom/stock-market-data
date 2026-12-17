"""Failure diagnostics never authorize requests or relay raw failures."""
from scripts import ordinary_eod_pre_origin as origin
from scripts import ordinary_eod_schedule_admission as schedule
from scripts.ordinary_eod_diagnostics import emit_hold
from test_ordinary_eod_occurrence import refs, repos
from test_ordinary_eod_pre_origin import fixture, NOW, PIN, ORIGINAL
from test_ordinary_eod_schedule_admission import scenario


def fail(*args):
    raise RuntimeError('private sentinel')


def test_schedule_receipt_failure_still_held_and_has_no_reservation(tmp_path, repos):
    args = scenario(tmp_path, repos)
    before = refs(repos[0])
    diagnostic = []
    assert schedule.admit(**dict(args, request=fail), diagnostic=diagnostic) == 'held'
    assert diagnostic == ['schedule_run_receipt']
    assert refs(repos[0]) == before


def test_schedule_store_failure_still_held_and_has_no_reservation(tmp_path, repos, monkeypatch):
    args = scenario(tmp_path, repos)
    before = refs(repos[0])
    monkeypatch.setattr(schedule, 'resolve_snapshot', fail)
    diagnostic = []
    assert schedule.admit(**args, diagnostic=diagnostic) == 'held'
    assert diagnostic == ['store_snapshot']
    assert refs(repos[0]) == before


def test_premarket_classification_distinguishes_api_and_control_read_failures(repos):
    head, _, _, request, control = fixture(repos)
    for api, reader, expected, phases in [
        (fail, control, None, ['origin_run_jobs_read']),
        (request, fail, None, ['origin_control_read']),
        (request, control, 'premarket', []),
    ]:
        diagnostic = []
        assert origin.verify_origin(ORIGINAL, head, PIN, now=NOW, request=api,
                                    read_control=reader, classify_only=True,
                                    diagnostic=diagnostic) == expected
        assert diagnostic == phases


def test_only_fixed_values_reach_logs_and_summary(tmp_path, capsys):
    path = tmp_path / 'summary'
    env = {'GITHUB_STEP_SUMMARY': str(path)}
    emit_hold('schedule', 'private sentinel', env=env)
    assert not path.exists()
    assert capsys.readouterr().err == ''
    emit_hold('schedule', 'store_snapshot', env=env)
    assert path.read_text() == '`ORDINARY_EOD_HOLD: schedule/store_snapshot`\n'
    assert capsys.readouterr().err == 'ORDINARY_EOD_HOLD: schedule/store_snapshot\n'
    emit_hold('schedule', 'store_snapshot', env={'GITHUB_STEP_SUMMARY': str(tmp_path)})


def test_existing_reservation_still_stops_and_is_not_a_boundary_failure(tmp_path, repos, monkeypatch):
    args = scenario(tmp_path, repos)
    before = refs(repos[0])
    monkeypatch.setattr(schedule, 'reserve_ordinary_eod_occurrence', lambda *a, **kw: 'existing')
    diagnostic = []
    assert schedule.admit(**args, diagnostic=diagnostic) == 'existing'
    assert diagnostic == ['reservation']
    assert refs(repos[0]) == before
