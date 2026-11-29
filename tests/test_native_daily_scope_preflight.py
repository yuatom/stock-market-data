import os
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
from unittest import TestCase
import yaml

from scripts.native_daily_scope_preflight import reason

ROOT=Path(__file__).resolve().parents[1]
C='a'*40
A='b'*64
REF='refs/heads/basis-daily-authority/'+C+'/'+A


class NativeDailyScopePreflight(TestCase):
    def test_read_only_exact_ref_and_safe_states(self):
        for status, out, expected in (
            (0, f"{'c'*40}\t{REF}\n", 'present'),
            (0, f"{'c'*40}\t{REF}/extra\n", 'unverified'),
            (0, f"{'c'*40}\t{REF}\n{'d'*40}\t{REF}\n", 'unverified'),
            (2, '', 'absent'),
            (2, 'unexpected\n', 'unverified'),
            (128, '', 'unverified'),
        ):
            def run(*args,**kw):
                self.assertEqual(args[0],['git','ls-remote','--refs','--exit-code','origin',REF])
                self.assertEqual(kw['timeout'],10)
                return subprocess.CompletedProcess(args[0],status,out,'' if status in (0,2) else 'private transport detail')
            with self.subTest(status=status,out=out):
                self.assertEqual(reason(C,A,run=run),expected)
        def should_not_run(*args,**kwargs):
            self.fail('invalid identity queried')
        self.assertEqual(reason('main',A,run=should_not_run),'unverified')
        self.assertEqual(reason(C,'',run=should_not_run),'unverified')

    def test_native_requires_preflight_and_public_ordinary_keeps_budget_gate(self):
        caller=yaml.safe_load((ROOT/'.github/workflows/market-data-collector.yml').read_text())
        job=caller['jobs']['native_daily_basis']
        self.assertIn("needs.run.outputs.ordinary_eod_budget_durable == 'true'",job['if'])
        self.assertIn("needs.run.outputs.native_scope_preflight == 'present'",job['if'])
        runtime=yaml.safe_load((ROOT/'.github/workflows/market-data-collector-runtime.yml').read_text())
        step=next(s for s in runtime['jobs']['collect']['steps'] if s.get('id')=='native_scope_ref')
        self.assertIn("steps.durable_publication.outputs.ordinary_eod_budget_durable == 'true'",step['if'])
        self.assertNotIn('TWELVE_DATA_API_KEY',str(step))
        mapping=runtime['jobs']['collect']['outputs']
        self.assertIn('steps.native_scope_ref.outputs.native_scope_preflight', mapping['native_scope_preflight'])

    def test_actual_shell_keeps_ordinary_success_on_missing_or_unreadable_scope(self):
        runtime=yaml.safe_load((ROOT/'.github/workflows/market-data-collector-runtime.yml').read_text())
        step=next(s for s in runtime['jobs']['collect']['steps'] if s.get('id')=='native_scope_ref')
        harness = r"""
python() {
  [[ "$FAKE_STATE" != broken ]] || return 2
  printf '%s\n' "$FAKE_STATE" > "$NATIVE_SCOPE_STATE"
  printf '%s\n' 'not public raw transport output'
}
"""
        for received,expected in (('present','present'),('absent','absent'),
                                  ('unverified','unverified'),('invalid','unverified'),('broken','unverified')):
            with self.subTest(received=received),TemporaryDirectory() as tmp:
                target=Path(tmp)/'out'
                env=dict(os.environ,RUNNER_TEMP=tmp,GITHUB_OUTPUT=str(target),FAKE_STATE=received)
                result=subprocess.run(['bash','-c',harness+step['run']],env=env,text=True,capture_output=True)
                self.assertEqual(result.returncode,0)
                self.assertEqual(target.read_text(),f'native_scope_preflight={expected}\n')
                self.assertEqual(result.stdout,'')
                self.assertEqual([p.name for p in Path(tmp).iterdir()],['out'])
