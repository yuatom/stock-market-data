from pathlib import Path
import os
import subprocess
import unittest
import yaml

ROOT=Path(__file__).resolve().parents[1]
WORKFLOW=ROOT/'.github/workflows/market-data-collector-runtime.yml'
OLD=ROOT/'.github/workflows/market-data-collector.yml'
PIN='e04742d6ad03ba333310bab880c8ffa7abecb33f'
class PrivateProductionEntry(unittest.TestCase):
    def setUp(self):
        self.doc=yaml.safe_load(WORKFLOW.read_text())
        self.steps=self.doc['jobs']['staged_private_entry']['steps']
        self.guard=next(s for s in self.steps if s['name']=='Authorize staged private production entry')
        self.base=dict(CALLER_REPOSITORY='yuatom/chatgpt-workspace',CALLER_PRIVATE='true',
            CALLER_REF='refs/heads/main',CALLER_ACTOR='yuatom',CALLER_TRIGGERING_ACTOR='yuatom',
            CALLER_OWNER_ID='10399225',CALLER_ACTOR_ID='10399225',CALLER_ATTEMPT='1',
            OWNER_SWITCH='validate',PRIVATE_PIN=PIN,SMOKE_PIN='',EVENT='schedule',KIND='schedule',
            SCHEDULE='5 7 * * 1-5',ACTUAL_SCHEDULE='5 7 * * 1-5',
            MODE='',DATE='',CONTROL_BRANCH='',CONTROL_REF='',RELAY_ACTION='',RELAY_BRANCH='',
            RELAY_COMMIT='',NATIVE_ONLY='false',NATIVE_DAY='',NATIVE_PIN='',MINUTE_PROOF='',ACTUAL_WORKFLOW_REF='yuatom/chatgpt-workspace/.github/workflows/market-data-collector-private.yml@refs/heads/main')
    def execute(self,**diff):
        return subprocess.run(['bash','-c',self.guard['run']],env=os.environ|self.base|diff,
                              capture_output=True).returncode
    def test_all_eleven_schedule_slots_are_accepted_only_in_private_owner(self):
        doc=yaml.safe_load(OLD.read_text())
        slots=doc.get(True,doc.get('on'))['schedule']
        cron=[d['cron'] for d in slots if d.get('timezone') == 'America/New_York']
        self.assertEqual(len(cron),11)
        utc={d['cron'] for d in slots if d.get('timezone') == 'Etc/UTC'}
        self.assertEqual(utc, {'5 11 * * 1-5', '5 12 * * 1-5'} |
                         {f'{m} {h} * * 1-5' for m in (6,21,36,51) for h in (20,21)})
        for expression in utc:
            self.assertNotEqual(self.execute(SCHEDULE=expression,ACTUAL_SCHEDULE=expression),0)
        for expression in cron:
            with self.subTest(expression=expression):
                self.assertEqual(self.execute(SCHEDULE=expression,ACTUAL_SCHEDULE=expression),0)
                self.assertNotEqual(self.execute(SCHEDULE=expression,ACTUAL_SCHEDULE=expression,OWNER_SWITCH=''),0)
        for bad in ({'PRIVATE_PIN':'a'*40},{'CALLER_PRIVATE':'false'},{'ACTUAL_SCHEDULE':'10 7 * * 1-5'},
                    {'SCHEDULE':'0 0 * * *','ACTUAL_SCHEDULE':'0 0 * * *'},{'CALLER_ATTEMPT':'2'},
                    {'ACTUAL_WORKFLOW_REF':'yuatom/chatgpt-workspace/.github/workflows/other.yml@refs/heads/main'}):
            self.assertNotEqual(self.execute(**bad),0)
    def test_requests_use_exact_relay_and_manual_modes_remain_separate(self):
        req=dict(EVENT='repository_dispatch',KIND='push',ACTUAL_SCHEDULE='',SCHEDULE='',
                 CONTROL_BRANCH='collector-requests',CONTROL_REF='a'*40,
                 RELAY_ACTION='market-collector-request-v1',RELAY_BRANCH='collector-requests',RELAY_COMMIT='a'*40)
        self.assertEqual(self.execute(**req),0)
        self.assertEqual(self.execute(**(req|{'CONTROL_BRANCH':'maintenance-requests','RELAY_BRANCH':'maintenance-requests'})),0)
        for bad in ({'RELAY_ACTION':'other'},{'CONTROL_REF':'main'},{'RELAY_COMMIT':'b'*40},{'MODE':'close'}):
            self.assertNotEqual(self.execute(**(req|bad)),0)
        manual=dict(EVENT='workflow_dispatch',KIND='workflow_dispatch',ACTUAL_SCHEDULE='',SCHEDULE='',
                    MODE='historical_context_repair',DATE='2026-11-27')
        self.assertEqual(self.execute(**manual),0)
        self.assertNotEqual(self.execute(**(manual|{'MODE':'daily_basis_only'})),0)
    def test_readiness_schedule_uses_separate_readonly_kind(self):
        doc=yaml.safe_load((ROOT/'.github/workflows/extended-hours-readiness.yml').read_text())
        cron=[d['cron'] for d in doc.get(True,doc.get('on'))['schedule']]
        self.assertEqual(len(cron),2)
        for expression in cron:
            with self.subTest(expression=expression):
                fixture=dict(SCHEDULE=expression,ACTUAL_SCHEDULE=expression)
                self.assertEqual(self.execute(**fixture,KIND='readiness'),0)
                self.assertNotEqual(self.execute(**fixture),0)
                self.assertNotEqual(self.execute(**fixture,KIND='readiness',MODE='close'),0)
        self.assertNotEqual(self.execute(KIND='readiness'),0)

    def test_discovery_relay_separate_and_uses_immutable_branch_check(self):
        fixture=dict(EVENT='repository_dispatch',KIND='discovery',ACTUAL_SCHEDULE='',SCHEDULE='',
                     CONTROL_BRANCH='discovery-requests',CONTROL_REF='a'*40,
                     RELAY_ACTION='market-discovery-request-v1',RELAY_BRANCH='discovery-requests',RELAY_COMMIT='a'*40)
        self.assertEqual(self.execute(**fixture),0)
        for bad in ({'KIND':'push'},{'RELAY_ACTION':'market-collector-request-v1'},
                    {'CONTROL_BRANCH':'collector-requests','RELAY_BRANCH':'collector-requests'},
                    {'RELAY_COMMIT':'b'*40},{'MODE':'close'},{'CALLER_ATTEMPT':'2'}):
            with self.subTest(bad=bad):
                self.assertNotEqual(self.execute(**(fixture|bad)),0)
        for name in ('Checkout exact private relay control ref','Verify private relay source branch'):
            step=next(s for s in self.steps if s['name']==name)
            self.assertIn("inputs.trigger_kind == 'discovery'",step['if'])

    def test_staged_owner_guard_precedes_checkouts(self):
        self.assertIs(self.guard,self.steps[0])
        checkout=next(s for s in self.steps if s['name']=='Checkout exact private relay control ref')
        self.assertEqual(checkout['with']['repository'],'yuatom/stock-market-data')
        self.assertIs(checkout['with']['persist-credentials'],False)
        self.assertEqual(self.doc['jobs']['staged_private_entry']['permissions'],{'contents':'read'})
        self.assertIn("inputs.private_route_compute_sha == ''",self.doc['jobs']['collect']['if'])
        self.assertIn("github.repository != 'yuatom/chatgpt-workspace'",self.doc['jobs']['collect']['if'])
        for kind in ('readiness', 'discovery'):
            self.assertIn(f"inputs.trigger_kind != '{kind}'",self.doc['jobs']['collect']['if'])
        self.assertFalse(any('secrets.' in str(step) for step in self.steps))
        self.assertFalse(any(step.get('with',{}).get('path')=='store' for step in self.steps))
