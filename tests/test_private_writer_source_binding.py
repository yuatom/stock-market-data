from pathlib import Path
import subprocess
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / '.github' / 'workflows'
PUBLIC_COMPUTE = 'yuatom/stock-market-data'

class WriterSourceBinding(unittest.TestCase):
    def test_caller_repository_never_supplies_compute_code(self):
        for workflow in ('market-data-collector-runtime', 'dynamic-candidate-runtime',
                         'extended-hours-readiness-runtime'):
            jobs = yaml.safe_load((WORKFLOWS / f'{workflow}.yml').read_text())['jobs']
            steps = [step for job in jobs.values() for step in job.get('steps', [])]
            actions = [s['with'] for s in steps if str(s.get('uses', '')).startswith('actions/checkout@')
                       and s.get('with', {}).get('path') == 'compute']
            self.assertGreater(len(actions), 0)
            for action in actions:
                with self.subTest(workflow=workflow, ref=action.get('ref')):
                    self.assertEqual(action.get('repository'), PUBLIC_COMPUTE)

    def test_caller_repository_never_supplies_immutable_control_branch(self):
        for workflow in ('market-data-collector-runtime', 'dynamic-candidate-runtime'):
            jobs = yaml.safe_load((WORKFLOWS / f'{workflow}.yml').read_text())['jobs']
            steps = [step for job in jobs.values() for step in job.get('steps', [])]
            actions = [s['with'] for s in steps if str(s.get('uses', '')).startswith('actions/checkout@')
                       and s.get('with', {}).get('path') == 'control']
            self.assertGreater(len(actions), 0)
            for action in actions:
                with self.subTest(workflow=workflow, ref=action.get('ref')):
                    self.assertEqual(action.get('repository'), PUBLIC_COMPUTE)
                    self.assertEqual(action['ref'], '${{ inputs.control_ref }}')

    def test_readiness_private_guard_precedes_store_checkout_and_only_allows_real_slot(self):
        doc = yaml.safe_load((WORKFLOWS / 'extended-hours-readiness-runtime.yml').read_text())
        call = doc.get(True, doc.get('on'))['workflow_call']
        self.assertEqual(call['inputs']['private_writer_compute_sha']['default'], '')
        self.assertTrue(call['secrets']['MARKET_DATA_STORE_TOKEN']['required'])
        job = doc['jobs']['evaluate']
        self.assertIn("vars.PRIVATE_MARKET_ROUTE_MODE == 'live'", job['if'])
        steps = job['steps']
        guard = steps[0]
        self.assertEqual(guard['name'], 'Authorize private readiness writer')
        self.assertNotIn('secrets.', str(guard))
        env = dict(PRIVATE_REPO='true', OWNER_ID='10399225', ACTOR_ID='10399225',
                   OWNER='yuatom', ACTOR='yuatom', TRIGGERING_ACTOR='yuatom', ATTEMPT='1',
                   WORKFLOW_REF='yuatom/chatgpt-workspace/.github/workflows/market-data-collector-private.yml@refs/heads/main',
                   RUNTIME_PIN='a'*40, REVIEWED_PIN='a'*40, ACTUAL_EVENT='schedule', ACTUAL_SCHEDULE='30 7 * * 1-5',
                   REPOSITORY='yuatom/chatgpt-workspace', WRITER_MODE='live')
        test_case = lambda **kw: subprocess.run(['bash', '-c',guard['run']],env=env|kw,capture_output=True).returncode
        self.assertEqual(test_case(),0)
        self.assertEqual(test_case(ACTUAL_SCHEDULE='0 17 * * 1-5'),0)
        for cases in [dict(RUNTIME_PIN='main'), dict(RUNTIME_PIN='b'*40), dict(OWNER_ID='5'), dict(ATTEMPT='2'),
                      dict(ACTUAL_EVENT='workflow_dispatch'), dict(ACTUAL_SCHEDULE='5 7 * * 1-5'),
                      dict(PRIVATE_REPO='false'),dict(WRITER_MODE='validate'),dict(WORKFLOW_REF='other')]:
            with self.subTest(case=cases):
                self.assertNotEqual(test_case(**cases),0)
        compute = next(step for step in steps if step.get('with',{}).get('path') == 'compute')
        self.assertIn('inputs.private_writer_compute_sha',compute['with']['ref'])

    def test_standard_private_writer_guard_does_not_enable_native_or_manual_routes(self):
        doc = yaml.safe_load((WORKFLOWS / 'market-data-collector-runtime.yml').read_text())
        call = doc.get(True, doc.get('on'))['workflow_call']
        self.assertIn('private_writer_compute_sha', call['inputs'])
        job = doc['jobs']['collect']
        self.assertIn("vars.PRIVATE_MARKET_ROUTE_MODE == 'live'", job['if'])
        guard = job['steps'][0]
        self.assertEqual(guard['name'],'Authorize private scheduled and request writer')
        self.assertNotIn('secrets.', str(guard))
        env = dict(REPO='yuatom/chatgpt-workspace', PRIVATE='true',
                   ACTOR_ID='10399225', OWNER_ID='10399225', ACTOR='yuatom',
                   TRIGGERING_ACTOR='yuatom', ATTEMPT='1', MODE='live',
                   WORKFLOW_REF='yuatom/chatgpt-workspace/.github/workflows/market-data-collector-private.yml@refs/heads/main',
                   WRITER_PIN='a'*40, REVIEWED_PIN='a'*40, STAGED_PIN='', SMOKE_PIN='', NATIVE='false',
                   NATIVE_DAY='', NATIVE_PIN='', MINUTE_PROOF='', MANUAL_MODE='', TARGET_DATE='',
                   EVENT='schedule', LOGICAL_KIND='schedule', REAL_CRON='5 7 * * 1-5',
                   INPUT_CRON='5 7 * * 1-5', ACTION='', BRANCH='', INPUT_BRANCH='', REF='', INPUT_REF='')
        test_case = lambda **kw: subprocess.run(['bash','-c',guard['run']],env=env|kw,capture_output=True).returncode
        self.assertEqual(test_case(),0)
        for bad in [dict(WRITER_PIN='main'),dict(WRITER_PIN='b'*40),dict(STAGED_PIN='b'*40),dict(NATIVE='true'),
                    dict(MANUAL_MODE='close'),dict(INPUT_CRON='30 7 * * 1-5'),
                    dict(MODE='validate'),dict(EVENT='workflow_dispatch'),dict(PRIVATE='false')]:
            with self.subTest(changes=bad):
                self.assertNotEqual(test_case(**bad),0)
        relay=dict(EVENT='repository_dispatch', LOGICAL_KIND='push', REAL_CRON='',INPUT_CRON='',
                   ACTION='market-collector-request-v1',BRANCH='collector-requests',
                   INPUT_BRANCH='collector-requests', REF='b'*40, INPUT_REF='b'*40)
        self.assertEqual(test_case(**relay),0)
        self.assertNotEqual(test_case(**(relay|dict(REF='c'*40))),0)
        self.assertNotEqual(test_case(**(relay|dict(ACTION='market-discovery-request-v1'))),0)

    def test_private_relay_claim_must_precede_supplier_and_publication(self):
        doc = yaml.safe_load((WORKFLOWS / 'market-data-collector-runtime.yml').read_text())
        steps = doc['jobs']['collect']['steps']
        positions = {step['name']: i for i, step in enumerate(steps)}
        claim = steps[positions['Reserve stable private relay request']]
        self.assertEqual(claim['id'], 'relay_claim')
        self.assertIn("inputs.private_writer_compute_sha != ''", claim['if'])
        self.assertLess(positions['Resolve and validate collector invocation'], positions[claim['name']])
        for target in ('Collect qualified facts into private Store checkout', 'Rebuild private Store inventory',
                       'Build Store publication manifest', 'Persist private Store only',
                       'Verify durable Store publication'):
            self.assertLess(positions[claim['name']], positions[target])
            self.assertIn("steps.relay_claim.outputs.decision == 'reserved'", steps[positions[target]]['if'])

    def test_every_private_writer_uses_owner_reviewed_compute_before_store_access(self):
        pairs=(('market-data-collector-runtime','collect','Authorize private scheduled and request writer'),
               ('dynamic-candidate-runtime','collect','Authorize private discovery ingress'),
               ('extended-hours-readiness-runtime','evaluate','Authorize private readiness writer'))
        for workflow, job, step_name in pairs:
            doc=yaml.safe_load((WORKFLOWS / f'{workflow}.yml').read_text())
            first=doc['jobs'][job]['steps'][0]
            with self.subTest(workflow=workflow):
                self.assertEqual(first['name'],step_name)
                self.assertEqual(first['env']['REVIEWED_PIN'], "${{ vars.PRIVATE_MARKET_WRITER_COMPUTE_SHA }}")
                self.assertIn('== "$REVIEWED_PIN"',first['run'])

    def test_private_publication_exits_before_any_legacy_rebase(self):
        for workflow, job, step_name in (
            ('market-data-collector-runtime','collect','Persist private Store only'),
            ('extended-hours-readiness-runtime','evaluate','Persist readiness control state only'),
        ):
            doc=yaml.safe_load((WORKFLOWS / f'{workflow}.yml').read_text())
            step=next(s for s in doc['jobs'][job]['steps'] if s['name']==step_name)
            program=step['run']
            with self.subTest(workflow=workflow):
                self.assertIn('inputs.private_writer_compute_sha',step['env']['PRIVATE_WRITER_ACTIVE'])
                pos=program.index("if [[ \"$PRIVATE_WRITER_ACTIVE\" == 'true' ]]; then")
                tail=program[pos:program.index('git pull --rebase',pos)]
                self.assertIn('push_proof_store_commit.py',tail)
                self.assertIn('--attempts 1',tail)
                self.assertIn('exit 0',tail)

    def test_readiness_public_schedule_can_stop_without_disabling_private_runtime(self):
        old=yaml.safe_load((WORKFLOWS / 'extended-hours-readiness.yml').read_text())
        runtime=yaml.safe_load((WORKFLOWS / 'extended-hours-readiness-runtime.yml').read_text())
        events=lambda value: set(value.get(True,value.get('on')))
        self.assertEqual(events(old),{'workflow_dispatch','schedule'})
        self.assertEqual(events(runtime),{'workflow_call'})
        self.assertEqual(old['jobs']['evaluate']['uses'],'./.github/workflows/extended-hours-readiness-runtime.yml')
        self.assertEqual(runtime['concurrency']['group'],'market-data-collector')
