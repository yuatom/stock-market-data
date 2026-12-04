import json
from pathlib import Path

import pytest
import yaml

from scripts import retained_daily_suffix_authority as a
from scripts import retained_daily_suffix_dispatch as d

ROOT=Path(__file__).resolve().parents[1]
HEAD='1'*40
KEY='2'*64

def test_event_opaque_only(tmp_path):
    path=tmp_path/'event.json'
    inputs=dict(operation=a.OPERATION,expected_compute_sha=HEAD,
                request_json=json.dumps(dict(kind=a.KIND,commitment=KEY)))
    def configure(ref='main',**kwargs):
        path.write_text(json.dumps(dict(ref=ref,inputs=inputs|kwargs)))
        return {'GITHUB_EVENT_PATH':str(path)}
    assert d.public_inputs(configure())==(HEAD,KEY)
    for env in (configure('untrusted'),):
        with pytest.raises(ValueError): d.public_inputs(env)
    for extra in [dict(operation='gld'),dict(request_json='{"kind":"bad","commitment":"123"}'),
                  dict(symbol='AAA'),dict(expected_compute_sha='../')]:
        with pytest.raises(ValueError): d.public_inputs(configure(**extra))

def test_existing_workflow_reuses_lock_and_only_store_secret():
    workflow=yaml.load((ROOT/a.WORKFLOW).read_text(),Loader=yaml.BaseLoader)
    assert set(workflow['on'])=={'workflow_dispatch'}
    assert a.OPERATION in workflow['on']['workflow_dispatch']['inputs']['operation']['options']
    jobs=workflow['jobs']
    job=jobs['replay_retained_native_daily_suffix']
    assert job['concurrency']==jobs['reconcile']['concurrency']
    assert "github.actor_id == '10399225'" in job['if'] and "github.run_attempt == 1" in job['if']
    refs=[s.get('with',{}).get('token') for s in job['steps'] if 'token' in s.get('with',{})]
    assert refs==['${{ secrets.MARKET_DATA_STORE_TOKEN }}']
    assert set(job['steps'][-1]['env'])=={'MARKET_DATA_STORE_TOKEN'}
    assert 'retained_daily_suffix_dispatch' in job['steps'][-1]['run']

def test_safe_failure_phase_without_private_values(monkeypatch,capsys):
    def fail(*args,phase,**kwargs):
        phase('STORE_BASE')
        raise RuntimeError('must not leak secrets or private filenames')
    monkeypatch.setattr(d,'execute',fail)
    assert d.main()==1
    assert json.loads(capsys.readouterr().out)==dict(status='RETAINED_NATIVE_SUFFIX_UNCONFIRMED',
                                                   phase='STORE_BASE')
