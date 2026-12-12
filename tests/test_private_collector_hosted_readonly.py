import os
from pathlib import Path
import subprocess
import unittest

import yaml


RUNTIME=Path(__file__).resolve().parents[1]/'.github/workflows/market-data-collector-runtime.yml'

class PrivateHostedCollectorReadonly(unittest.TestCase):
    def setUp(self):
        definition=yaml.safe_load(RUNTIME.read_text())
        self.workflow=definition.get(True,definition.get('on'))['workflow_call']
        self.steps=definition['jobs']['collect']['steps']
        self.step={s.get('name',''):s for s in self.steps}

    def test_exact_private_owner_smoke_before_any_checkout(self):
        guard=self.step['Authorize exact private Store smoke']
        first_checkout=next(s for s in self.steps if 'actions/checkout@' in s.get('uses',''))
        self.assertLess(self.steps.index(guard), self.steps.index(first_checkout))
        base=dict(CALLER_REPOSITORY='yuatom/stock-market-data-store',CALLER_PRIVATE='true',
                  CALLER_EVENT='workflow_dispatch',TRIGGER_KIND='workflow_dispatch',
                  CALLER_REF='refs/heads/main',CALLER_ACTOR_ID='10399225',CALLER_OWNER_ID='10399225',
                  CALLER_ATTEMPT='1',CALLER_ACTOR='yuatom',TRIGGERING_ACTOR='yuatom',
                  LOGICAL_MODE='smoke_readonly',PINNED_COMPUTE='f9c0cf9255a83020ebff0201bd39b03e2f8217a4',
                  CONTROL_REF='',CONTROL_BRANCH='',LOGICAL_SCHEDULE='',TARGET_DATE='',
                  NATIVE_ONLY='false',NATIVE_ORDINARY_DAY='',NATIVE_ORDINARY_PIN='',MINUTE_COMMITMENT='')
        for changed,expected in [({},0),({'CALLER_PRIVATE':'false'},1),({'CALLER_REF':'refs/heads/other'},1),
                ({'CALLER_REPOSITORY':'other/stock-market-data-store'},1),({'CALLER_ATTEMPT':'2'},1),
                ({'CALLER_ACTOR_ID':'42'},1),({'TRIGGERING_ACTOR':'other'},1),
                ({'LOGICAL_MODE':'previous_session_eod'},1),({'PINNED_COMPUTE':'main'},1),
                ({'PINNED_COMPUTE':''},1),({'PINNED_COMPUTE':'a'*40},1),({'TARGET_DATE':'2026-11-27'},1),({'CONTROL_REF':'b'*40},1),
                ({'LOGICAL_SCHEDULE':'5 7 * * 1-5'},1),({'NATIVE_ONLY':'true'},1)]:
            with self.subTest(changed=changed):
                r=subprocess.run(['bash','-c',guard['run']],env=os.environ|base|changed,capture_output=True)
                self.assertEqual(r.returncode,expected,r.stdout+r.stderr)

    def test_private_reads_only_caller_commit_and_pinned_public_compute(self):
        checkout=self.step['Checkout immutable private Store smoke input']
        self.assertEqual(checkout['with']['ref'],'${{ github.sha }}')
        self.assertIs(checkout['with']['persist-credentials'],False)
        self.assertNotIn('token',checkout['with'])
        source=self.step['Checkout pinned public compute for private smoke']
        self.assertEqual(source['with']['repository'],'yuatom/stock-market-data')
        self.assertIn('inputs.private_smoke_compute_sha',source['with']['ref'])
        self.assertTrue(self.step['Checkout current public compute contract']['with']['ref'].endswith(" || 'main' }}"))
        self.assertIn("inputs.private_smoke_compute_sha == ''",self.step['Checkout current public compute contract']['if'])
        for name in ('Quietly clone private Market Data Store','Verify required secrets','Set up Python','Install bounded runtime dependency'):
            self.assertIn("inputs.private_smoke_compute_sha == ''",self.step[name]['if'])
        for name in ('Persist private Store only','Verify durable Store publication','Collect qualified facts into private Store checkout'):
            self.assertIn("outputs.mode != 'smoke_readonly'",self.step[name]['if'])
        self.assertIs(self.workflow['secrets']['MARKET_DATA_STORE_TOKEN']['required'],False)

    def test_smoke_ignores_supplemental_series_but_keeps_required_guards(self):
        import json
        from tempfile import TemporaryDirectory
        from scripts import collection_universe as collection
        source=RUNTIME.parents[2]
        spec=collection.load_collection_universe(source/'config/collection-universe.json')
        symbols={symbol for symbol,_ in collection.daily_universe(spec)}
        baseline=[{'provider':'twelve_data_basic','symbol':s,
                   'record_count':116 if s=='SPCX' else 328,
                   'identity_effective_from':'2026-06-12' if s=='SPCX' else None,
                   'first_trade_date':'2026-06-12' if s=='SPCX' else '2025-08-08'} for s in sorted(symbols)]
        section=self.step['Read-only private Store smoke']['run'].split("<<'PY'\n",1)[1].rsplit('\nPY',1)[0]
        with TemporaryDirectory() as scratch:
            parent=Path(scratch).resolve()
            work=parent/'compute'
            work.mkdir()
            (work/'scripts').symlink_to(source/'scripts',target_is_directory=True)
            (work/'config').symlink_to(source/'config',target_is_directory=True)
            state=parent/'store/data/market-data/collector-state'
            state.mkdir(parents=True)
            (state/'migration-source-audit.json').touch()
            inv=parent/'inventory.json'
            section=section.replace('/tmp/market-data-inventory.json',str(inv))
            extra={'provider':'twelve_data_basic','symbol':'EXTRA','record_count':12}
            for series,expected in ((baseline+[extra],True),
                ([x for x in baseline if x['symbol']!='SPCX']+[extra],False),
                (baseline+[baseline[0]],False)):
                with self.subTest(extra=len(series)):
                    inv.write_text(json.dumps({'daily_series_summary':{'series':series},
                                               'session_capture_summary':['fixture'],'stage_snapshot_summary':['fixture']}))
                    result=subprocess.run(['python3','-c',section],cwd=work,capture_output=True,text=True)
                    self.assertEqual(result.returncode==0,expected,result.stderr)
                    if expected:
                        summary=json.loads(result.stdout)
                        self.assertEqual(summary['twelve_series'],len(symbols))
                        self.assertEqual(summary['supplemental_series'],1)
                        self.assertNotIn('EXTRA',result.stdout)
