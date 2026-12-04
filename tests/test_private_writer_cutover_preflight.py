import copy
import unittest
from scripts import private_writer_cutover_preflight as cutover


class PrivateCutoverPreflight(unittest.TestCase):
    def setUp(self):
        self.rows = [
            dict(id=i, path=f".github/workflows/{name}.yml",state='disabled_manually')
            for i,name in cutover.RETIRED_TRIGGER_WORKFLOWS.items()
        ] + [
            dict(id=890000001+i,path=f".github/workflows/{name}.yml",state='active')
            for i,name in enumerate(sorted(cutover.REUSABLE_OR_READONLY))
        ]
        self.queue = {x: dict(total_count=0,workflow_runs=[]) for x in cutover.ACTIVE_QUEUE_STATES}
        self.proof = dict(total_count=len(self.rows),workflows=self.rows)
        self.old_keys = dict(total_count=0,secrets=[])
        self.new_keys = dict(total_count=2,secrets=[dict(name=x) for x in sorted(cutover.PRIVATE_WRITER_NAMES)])

    def check(self):
        return cutover.evaluate(self.proof, self.queue, self.old_keys, self.new_keys)

    def test_readonly_and_reusable_files_can_stay_open_in_old_repo(self):
        self.assertEqual(self.check(),[])

    def test_old_active_triggers_or_running_job_never_pass(self):
        self.rows[0]['state']='active'
        self.queue['in_progress']=dict(total_count=1,workflow_runs=[dict(id=4500)])
        self.assertIn('legacy_trigger_active',self.check())
        self.assertIn('legacy_queue_not_drained',self.check())

    def test_old_secrets_must_be_absent_and_new_names_present(self):
        self.old_keys=dict(total_count=1,secrets=[dict(name='MARKET_DATA_STORE_TOKEN')])
        self.new_keys=dict(total_count=0,secrets=[])
        self.assertIn('legacy_writer_credential_still_configured',self.check())
        self.assertIn('private_writer_configuration_missing',self.check())

    def test_partial_or_unknown_inventory_fails_closed(self):
        for bad in ([],self.rows[:-1],self.rows+[dict(id=444,path='.github/workflows/new.yml',state='active')]):
            with self.subTest(size=len(bad)):
                original=copy.deepcopy(self.proof)
                self.proof['workflows']=bad
                self.assertIn('legacy_workflow_inventory_unverified',self.check())
                self.proof=original
        self.queue.pop('requested')
        self.assertIn('legacy_queue_unverified',self.check())


    def test_hosted_public_proof_checks_only_stop_and_drain(self):
        self.assertEqual(cutover.evaluate_public(self.proof,self.queue),[])
        self.rows[0]['state']='active'
        self.assertIn('legacy_trigger_active',cutover.evaluate_public(self.proof,self.queue))
        self.rows[0]['state']='disabled_manually'
        self.queue.pop('waiting')
        self.assertIn('legacy_queue_unverified',cutover.evaluate_public(self.proof,self.queue))

    def test_current_public_catchup_writer_must_be_stopped(self):
        path = '.github/workflows/ordinary-eod-after-premarket.yml'
        self.rows[:] = [row for row in self.rows if row['path'] != path]
        self.rows.append(dict(id=436584187, path=path, state='active'))
        self.proof['total_count'] = len(self.rows)
        self.assertEqual(self.check(), ['legacy_trigger_active'])
        self.rows[-1]['state'] = 'disabled_manually'
        self.assertEqual(self.check(), [])
        self.rows[-1]['id'] = 436584188
        self.assertEqual(self.check(), ['legacy_workflow_inventory_unverified'])
