import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import yaml
import backfill_market_data_tail as tail

ROOT=Path(__file__).resolve().parents[1]


class HistoricalTailTransport(TestCase):
    def test_private_owner_exact_and_public_identity_unchanged(self):
        compute='a'*40
        public=dict(GITHUB_ACTIONS='true',GITHUB_EVENT_NAME='workflow_dispatch',
                    GITHUB_REPOSITORY='yuatom/stock-market-data',GITHUB_REF='refs/heads/main',
                    GITHUB_SHA=compute)
        self.assertTrue(tail.authorized_execution_surface(public,compute))
        self.assertFalse(tail.authorized_execution_surface(public|{'GITHUB_SHA':'b'*40},compute))
        private=public|dict(GITHUB_REPOSITORY='yuatom/chatgpt-workspace',GITHUB_REPOSITORY_ID='1330351534',
          GITHUB_REPOSITORY_OWNER_ID='10399225',GITHUB_ACTOR_ID='10399225',GITHUB_ACTOR='yuatom',
          GITHUB_TRIGGERING_ACTOR='yuatom',GITHUB_RUN_ATTEMPT='1',GITHUB_SHA='b'*40,
          GITHUB_WORKFLOW_REF='yuatom/chatgpt-workspace/.github/workflows/market-data-collector-private.yml@refs/heads/main',
          PRIVATE_MARKET_ROUTE_MODE='live',PRIVATE_MARKET_WRITER_COMPUTE_SHA=compute,PRIVATE_CALLER_REPOSITORY='true')
        self.assertTrue(tail.authorized_execution_surface(private,compute))
        for changes in [
            dict(GITHUB_EVENT_NAME='schedule'),dict(GITHUB_REF='refs/heads/fix'),dict(GITHUB_RUN_ATTEMPT='2'),
            dict(PRIVATE_MARKET_WRITER_COMPUTE_SHA='b'*40),dict(GITHUB_ACTOR_ID='9'),
            dict(PRIVATE_CALLER_REPOSITORY='false'),dict(GITHUB_WORKFLOW_REF='other'),
            dict(PRIVATE_MARKET_ROUTE_MODE='validate'),
        ]:
            with self.subTest(changes=changes):
                self.assertFalse(tail.authorized_execution_surface(private|changes,compute))

    def test_shared_runtime_standard_scope_and_reject_before_private_credentials(self):
        old=yaml.safe_load((ROOT/'.github/workflows/market-data-collector.yml').read_text())
        self.assertEqual(old['jobs']['historical_tail']['uses'],'./.github/workflows/historical-tail-runtime.yml')
        self.assertEqual(old['jobs']['historical_tail']['permissions'],{'contents':'read','actions':'read'})
        runtime=yaml.safe_load((ROOT/'.github/workflows/historical-tail-runtime.yml').read_text())
        self.assertEqual(set(runtime.get(True,runtime.get('on'))),{'workflow_call'})
        job=runtime['jobs']['historical_tail']
        self.assertEqual(job['concurrency']['group'],'market-data-collector')
        first=job['steps'][0]
        self.assertNotIn('secrets.',str(first))
        self.assertIn("vars.PRIVATE_MARKET_WRITER_COMPUTE_SHA",str(first))
        self.assertEqual(job['steps'][1]['with']['repository'],'yuatom/stock-market-data')
        self.assertIn('--public-proof',job['steps'][2]['run'])
        self.assertNotIn('secrets.',str(job['steps'][2]))
        store=job['steps'][-2]
        self.assertEqual(store['with']['repository'],'yuatom/stock-market-data-store')
        self.assertNotIn('uses',job['steps'][-1])
        for step in job['steps'][:-2]:
            self.assertNotIn('secrets.',str(step))
        for step in job['steps']:
            if 'uses' in step:
                self.assertRegex(step['uses'],r'@[0-9a-f]{40}$')

    def test_inline_guard_rejects_bad_modes_and_uses_no_raw_credential(self):
        runtime=yaml.safe_load((ROOT/'.github/workflows/historical-tail-runtime.yml').read_text())
        step=runtime['jobs']['historical_tail']['steps'][0]
        code=compile(step['run'],'<historical tail checkout guard>','exec')
        env=dict(GITHUB_ACTIONS='true',GITHUB_EVENT_NAME='workflow_dispatch',
          GITHUB_REF='refs/heads/main',GITHUB_REPOSITORY='yuatom/chatgpt-workspace',
          GITHUB_REPOSITORY_ID='1330351534',GITHUB_REPOSITORY_OWNER_ID='10399225',
          GITHUB_ACTOR_ID='10399225',GITHUB_ACTOR='yuatom',GITHUB_TRIGGERING_ACTOR='yuatom',
          GITHUB_RUN_ATTEMPT='1',GITHUB_SHA='c'*40,
          GITHUB_WORKFLOW_REF='yuatom/chatgpt-workspace/.github/workflows/market-data-collector-private.yml@refs/heads/main',
          PRIVATE_CALLER_REPOSITORY='true',PRIVATE_MARKET_ROUTE_MODE='live',
          PRIVATE_MARKET_WRITER_COMPUTE_SHA='a'*40,EXPECTED_COMPUTE_SHA='a'*40,EXPECTED_STORE_SHA='b'*40,
          EXECUTION_DATE='2026-11-30',HISTORICAL_CUTOFF='2026-11-27',FIXED_SELECTION='{}',DYNAMIC_SELECTION='')
        with patch.dict(os.environ,env,clear=True):
            exec(code,{})
        for changes in (dict(GITHUB_EVENT_NAME='schedule'),dict(DYNAMIC_SELECTION='{}'),
                        dict(PRIVATE_MARKET_WRITER_COMPUTE_SHA='d'*40),dict(GITHUB_ACTOR_ID='0'),
                        dict(EXPECTED_STORE_SHA='main'),dict(HISTORICAL_CUTOFF='')):
            with self.subTest(changes=changes),patch.dict(os.environ,env|changes,clear=True),self.assertRaises(SystemExit):
                exec(code,{})
