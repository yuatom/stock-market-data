import json
from pathlib import Path
from unittest.mock import patch
import pytest

from scripts import reviewed_daily_price_correction_dispatch as D
from scripts import retained_price_only_slots as S


def test_reviewed_route_disabled_or_wrong_actor_never_reads_store(tmp_path):
    compute = tmp_path / 'compute'
    store = tmp_path / 'absent-store'
    event = tmp_path / 'event.json'
    pin = '1' * 40
    kind = D.KIND
    commitment = '2' * 64
    event.write_text(json.dumps({'inputs': {'operation':D.OPERATION, 'expected_compute_sha':pin,
                   'request_json':json.dumps({'kind':kind,'commitment':commitment})}}))
    env = dict(GITHUB_EVENT_PATH=str(event), GITHUB_EVENT_NAME='workflow_dispatch',
               GITHUB_REPOSITORY='yuatom/stock-market-data', GITHUB_REPOSITORY_ID='1335059162', GITHUB_REF='refs/heads/main',
               GITHUB_ACTOR='yuatom', GITHUB_ACTOR_ID='10399225', GITHUB_TRIGGERING_ACTOR='yuatom',
               GITHUB_RUN_ATTEMPT='1', GITHUB_WORKFLOW_SHA=pin, GITHUB_SHA=pin,
               GITHUB_WORKFLOW_REF=D.hosted.WORKFLOW_REF, GITHUB_RUN_ID='10')
    with patch.object(D.transport,'private_identity',side_effect=AssertionError('store accessed')):
        for invalid in (env, env | {D.ENABLED:'true', 'GITHUB_TRIGGERING_ACTOR':'not-owner'},
                        env | {D.ENABLED:'true', 'GITHUB_RUN_ATTEMPT':'2'},
                        env | {D.ENABLED:'true', 'GITHUB_REPOSITORY_ID':'9'},
                        env | {D.ENABLED:'true', 'GITHUB_EVENT_NAME':'schedule'}):
            with pytest.raises((ValueError,S.Hold)):
                D.run(compute,store,invalid)
    assert not store.exists()
    assert D.public_request(env | {D.ENABLED:'true'}) == (pin,'10',commitment)


def test_hosted_route_is_separate_and_shares_serialization():
    import yaml
    path = Path(__file__).resolve().parents[1] / '.github/workflows/reconcile-retained-daily.yml'
    text = path.read_text()
    workflow = yaml.safe_load(text)
    jobs = workflow['jobs']
    assert 'reconcile_historical_regular_ohlc' in jobs
    job = jobs['reconcile_reviewed_daily_price_correction']
    assert job['concurrency'] == jobs['reconcile']['concurrency']
    assert 'workflow_dispatch' in job['if'] and "github.run_attempt == 1" in job['if']
    assert D.ENABLED in job['if'] and D.OPERATION in job['if']
    assert 'MARKET_DATA_STORE_TOKEN' not in job['steps'][0].get('env',{})
    assert 'scripts.reviewed_daily_price_correction_dispatch' in job['steps'][-1]['run']
