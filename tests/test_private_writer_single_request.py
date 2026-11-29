import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import private_writer_single_request as writer

class PrivateSingleRequest(unittest.TestCase):
    def setUp(self):
        self.path = tempfile.TemporaryDirectory()
        self.addCleanup(self.path.cleanup)
        root = Path(self.path.name)
        self.origin = root / 'remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(self.origin)], check=True)
        self.first, self.second = root / 'first', root / 'second'
        for repo in (self.first, self.second):
            subprocess.run(['git','clone','-q',str(self.origin),str(repo)],check=True,capture_output=True)

    def reserve(self, repo=None, **changes):
        values = dict(route='collector-requests', request_day='2026-11-30', request_id='premarket-test-1',
                      payload_sha='a'*40, run_id='123', authority=lambda: True)
        return writer.reserve(self.first if repo is None else repo, **(values|changes))

    def test_same_durable_request_does_not_allow_second_supplier_attempt(self):
        self.assertEqual(self.reserve(), 'reserved')
        self.assertEqual(self.reserve(self.second, payload_sha='b'*40, run_id='456'), 'existing')
        self.assertEqual(self.reserve(self.second, request_id='premarket-test-2', run_id='456'), 'reserved')
        refs = subprocess.check_output(['git','-C',str(self.origin),'for-each-ref',
                                        '--format=%(refname)'],text=True).splitlines()
        self.assertEqual(len(refs),2)
        self.assertTrue(all(r.startswith(writer.CLAIM_PREFIX) for r in refs))

    def test_missing_activation_or_out_of_scope_never_writes(self):
        self.assertEqual(self.reserve(authority=lambda: False), 'not_authorized')
        self.assertEqual(self.reserve(request_id='bad/arg'), 'unverified')
        self.assertEqual(self.reserve(request_day='2026-11-31'), 'unverified')
        self.assertEqual(self.reserve(route='legacy'), 'unverified')
        self.assertEqual(self.reserve(), 'reserved')
