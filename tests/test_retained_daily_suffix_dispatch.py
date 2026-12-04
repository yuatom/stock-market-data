import json
import subprocess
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
    execution=job['steps'][-1]
    assert set(execution['env'])=={'MARKET_DATA_STORE_TOKEN','GIT_CONFIG_NOSYSTEM','GIT_CONFIG_GLOBAL'}
    assert execution['env']['GIT_CONFIG_NOSYSTEM']=='1'
    assert execution['env']['GIT_CONFIG_GLOBAL']=='/dev/null'
    assert 'unset GIT_CONFIG_PARAMETERS' in execution['run'] and 'export GIT_CONFIG_COUNT=0' in execution['run']
    assert 'retained_daily_suffix_dispatch' in job['steps'][-1]['run']

def test_safe_failure_phase_without_private_values(monkeypatch,capsys):
    def fail(*args,phase,**kwargs):
        phase('STORE_BASE')
        raise RuntimeError('must not leak secrets or private filenames')
    monkeypatch.setattr(d,'execute',fail)
    assert d.main()==1
    assert json.loads(capsys.readouterr().out)==dict(status='RETAINED_NATIVE_SUFFIX_UNCONFIRMED',
                                                   phase='STORE_BASE')

def test_hosted_ambient_git_config_cannot_block_or_redirect_scope(tmp_path,monkeypatch):
    def git(*args):
        subprocess.run(['git','-C',str(tmp_path),*args],check=True,capture_output=True)
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM','1')
    profile=tmp_path/'ambient'
    monkeypatch.setenv('GIT_CONFIG_GLOBAL',str(profile))
    git('init','-q')
    git('remote','add','origin','https://github.com/yuatom/stock-market-data')
    git('config','--global','url.https://mirror.example.invalid/.insteadOf','https://unrelated.example.invalid/')
    with pytest.raises(d.existing.ReconciliationError,match='RETAINED_GIT_ROUTING_INVALID'):
        d.existing._require_origin(tmp_path,d.COMPUTE)
    monkeypatch.setenv('GIT_CONFIG_GLOBAL','/dev/null')
    d.existing._require_origin(tmp_path,d.COMPUTE)
    git('config','--local','url.https://mirror.example.invalid/.insteadOf','https://github.com/')
    with pytest.raises(d.existing.ReconciliationError):
        d.existing._require_origin(tmp_path,d.COMPUTE)

def test_only_allowlisted_origin_reason_is_printed(monkeypatch,capsys):
    def fail(*args,phase,**kwargs):
        phase('COMPUTE_ORIGIN')
        raise d.existing.ReconciliationError('RETAINED_GIT_ROUTING_INVALID')
    monkeypatch.setattr(d,'execute',fail)
    assert d.main()==1
    actual=json.loads(capsys.readouterr().out)
    assert actual['phase']=='COMPUTE_ORIGIN' and actual['reason']=='RETAINED_GIT_ROUTING_INVALID'
