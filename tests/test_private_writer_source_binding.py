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
                         'extended-hours-readiness'):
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
        doc = yaml.safe_load((WORKFLOWS / 'extended-hours-readiness.yml').read_text())
        call = doc.get(True, doc.get('on'))['workflow_call']
        self.assertTrue(call['inputs']['private_writer_compute_sha']['required'])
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
                   RUNTIME_PIN='a'*40, ACTUAL_EVENT='schedule', ACTUAL_SCHEDULE='30 7 * * 1-5',
                   REPOSITORY='yuatom/chatgpt-workspace', WRITER_MODE='live')
        test_case = lambda **kw: subprocess.run(['bash', '-c',guard['run']],env=env|kw,capture_output=True).returncode
        self.assertEqual(test_case(),0)
        self.assertEqual(test_case(ACTUAL_SCHEDULE='0 17 * * 1-5'),0)
        for cases in [dict(RUNTIME_PIN='main'), dict(OWNER_ID='5'), dict(ATTEMPT='2'),
                      dict(ACTUAL_EVENT='workflow_dispatch'), dict(ACTUAL_SCHEDULE='5 7 * * 1-5'),
                      dict(PRIVATE_REPO='false'),dict(WRITER_MODE='validate'),dict(WORKFLOW_REF='other')]:
            with self.subTest(case=cases):
                self.assertNotEqual(test_case(**cases),0)
        compute = next(step for step in steps if step.get('with',{}).get('path') == 'compute')
        self.assertIn('inputs.private_writer_compute_sha',compute['with']['ref'])
