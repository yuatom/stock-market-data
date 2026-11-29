"""Native lane outcome is observable, but never a replacement for Store proof."""
from pathlib import Path
import contextlib
import io
import json
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import yaml

ROOT=Path(__file__).resolve().parents[1]


class NativeLaneOutcome(TestCase):
    def test_actual_read_only_steps_never_infer_native_success_from_job(self):
        caller=yaml.safe_load((ROOT/'.github/workflows/market-data-collector.yml').read_text())
        self.assertNotIn('native_daily_basis_status',caller['jobs'])  # no extra runner job
        runtime=yaml.safe_load((ROOT/'.github/workflows/market-data-collector-runtime.yml').read_text())
        steps=runtime['jobs']['collect']['steps']
        step=next(s for s in steps if s.get('name','').startswith('Report separate EOD lane'))
        self.assertNotIn('secrets.',str(step))
        self.assertIn('always()',step['if'])
        self.assertEqual(step['env']['NATIVE_ROUTE_STATUS'],'${{ steps.daily_basis_owner.outputs.native_basis_status }}')
        scenarios=(
            ('false','success','false','true','',{'ordinary_eod_job':'success','native_soxx_schedule':'unconfigured'}),
            ('false','success','true','false','',{'ordinary_eod_job':'success','native_soxx_schedule':'not_started'}),
            ('false','failure','true','true','',{'ordinary_eod_job':'failure','native_soxx_schedule':'held_ordinary_budget_unconfirmed'}),
            ('false','success','true','true','',{'ordinary_eod_job':'success','native_soxx_schedule':'pending_separate_job'}),
            ('true','success','true','true','complete',{'native_soxx':'complete'}),
            ('true','success','true','true','held',{'native_soxx':'held'}),
            ('true','success','true','true','',{'native_soxx':'unknown'}),
            ('true','success','true','true','hijacked payload',{'native_soxx':'unknown'}),
            ('true','failure','true','true','complete',{'native_soxx':'failed'}),
            ('true','failure','true','true','',{'native_soxx':'failed'}),
            ('true','cancelled','true','true','complete',{'native_soxx':'cancelled'}),
        )
        for mode,job,config,auto,status,expected in scenarios:
            with self.subTest(job=job,status=status),TemporaryDirectory() as temp, \
                    contextlib.redirect_stdout(io.StringIO()) as capture,patch.dict(os.environ,
                    dict(NATIVE_ONLY=mode,JOB_RESULT=job,NATIVE_CONFIGURED=config,NATIVE_AUTO_ELIGIBLE=auto,
                         ORDINARY_BUDGET_DURABLE='true' if job=='success' else 'false',
                         NATIVE_SCOPE_PREFLIGHT='present',NATIVE_ROUTE_STATUS=status,GITHUB_STEP_SUMMARY=str(Path(temp)/'summary')),clear=True):
                exec(compile(step['run'],'<existing read-only job summary step>','exec'),{})
                self.assertEqual(json.loads(capture.getvalue()),expected)
                for value in expected.values():
                    self.assertIn(value,(Path(temp)/'summary').read_text())
                self.assertNotIn('hijacked',capture.getvalue())

    def test_owner_shell_exports_only_exact_terminal_outputs_and_preserves_failures(self):
        import subprocess
        runtime=yaml.safe_load((ROOT/'.github/workflows/market-data-collector-runtime.yml').read_text())
        owner=next(s for s in runtime['jobs']['collect']['steps'] if s.get('id')=='daily_basis_owner')
        substitute='python() { printf "%s\\n" "$FAKE_OWNER_OUT"; return "$FAKE_OWNER_RC"; }\n'
        for raw,status,rc,expected_code in (
                ('FINITE_DAILY_BASIS_COMPLETE','complete',0,0),
                ('FINITE_DAILY_BASIS_HELD','held',0,0),
                ('unrelated private text','',0,2),
                ('unrelated private text','',17,17)):
            with self.subTest(raw=raw,rc=rc),TemporaryDirectory() as work:
                output=Path(work)/'output'
                env=os.environ|dict(GITHUB_OUTPUT=str(output),RUNNER_TEMP=work,
                    COMPUTE_SHA='a'*40,TRADE_DATE='2026-11-30',FAKE_OWNER_OUT=raw,FAKE_OWNER_RC=str(rc))
                result=subprocess.run(['bash','-c',substitute+owner['run']],env=env,text=True,capture_output=True)
                self.assertEqual(result.returncode,expected_code)
                if status:
                    self.assertEqual(output.read_text(),f'native_basis_status={status}\n')
                    self.assertEqual(result.stdout,raw+'\n')
                else:
                    self.assertFalse(output.exists())
                    self.assertNotIn(raw,result.stdout+result.stderr)

    def test_actual_ordinary_shell_publishes_durable_budget_gate_only_on_exact_readback(self):
        import subprocess
        import sys
        runtime=yaml.safe_load((ROOT/'.github/workflows/market-data-collector-runtime.yml').read_text())
        steps=runtime['jobs']['collect']['steps']
        persist=next(s['run'] for s in steps if s['name']=='Persist private Store only')
        verify=next(s['run'] for s in steps if s.get('id')=='durable_publication')
        # The verifier itself runs against real local Git. Only the credential
        # helper (private GitHub transport) is replaced with a local shell.
        harness='''
python() {
    if [[ "$2" == ../compute/scripts/quiet_private_store.py && "$3" == run ]]; then
        bash -euo pipefail
    else
        "$REAL_TEST_PYTHON" "$@"
    fi
}
git() {
    if [[ "${TEST_BLOCK_PUSH:-false}" == true && "$*" == 'push origin HEAD:main' ]]; then
        return 18
    fi
    command git "$@"
}
sleep() { :; }
export -f python git sleep
'''
        def git(path,*args):
            return subprocess.check_output(['git','-C',str(path),'-c','user.name=Test','-c',
                'user.email=test@example.invalid',*args],stderr=subprocess.DEVNULL,text=True).strip()
        for scenario in ('debit','no_op','lost_push','mismatched_budget','absent_expectation','absent_manifest'):
            with self.subTest(scenario=scenario),TemporaryDirectory() as temp:
                top=Path(temp).resolve();writer=top/'seed';remote=top/'remote.git';workspace=top/'store'
                writer.mkdir()
                (top/'compute').symlink_to(ROOT,target_is_directory=True)
                git(top,'init','-q','--bare','--initial-branch=main',str(remote))
                git(writer,'init','-qb','main');git(writer,'remote','add','origin',str(remote))
                data=writer/'data/market-data';data.mkdir(parents=True)
                (data/'baseline.json').write_text('{}\n')
                md='collector-state/2026-11/test-publication.json'
                manifest=data/md;manifest.parent.mkdir(parents=True)
                manifest.write_text(json.dumps(dict(schema_version=1,request_id='fixture-1',
                    trade_date='2026-11-30',stage='previous_session_eod',
                    required_outputs=[dict(path='baseline.json',
                        blob_sha=git(writer,'hash-object',str(data/'baseline.json')))])))
                git(writer,'add','.');git(writer,'commit','-qm','retained initial')
                git(writer,'push','-q','origin','main')
                git(top,'clone','-q','--no-local',str(remote),'store')
                baseline=git(remote,'rev-parse','main')
                output=top/'workflow-output'
                env=os.environ|dict(REAL_TEST_PYTHON=sys.executable,MODE='previous_session_eod',
                    TRADE_DATE='2026-11-30',COMPUTE_SHA='a'*40,PUBLICATION_MANIFEST_PATH='' if scenario=='absent_manifest' else md,
                    SCHEDULED_ORDINARY_EOD='true',PRIVATE_WRITER_ACTIVE='false',PRIMARY_CREDENTIAL_PRESENT='true',ORDINARY_PRIMARY_BUDGET_OPEN='true',
                    RUNNER_TEMP=str(top),GITHUB_OUTPUT=str(output),TEST_BLOCK_PUSH='true' if scenario=='lost_push' else 'false')
                relative='data/market-data/collector-state/2026-11/2026-11-30-twelve-data-budget.json'
                if scenario in ('debit','lost_push','mismatched_budget'):
                    budget=workspace/relative;budget.parent.mkdir(parents=True,exist_ok=True)
                    budget.write_text('{"credits":1,"minutes":{},"trade_date":"2026-11-30"}\n')
                def act(script):
                    return subprocess.run(['bash','-euo','pipefail','-c',harness+script],cwd=workspace,
                        env=env,capture_output=True,text=True)
                push=act(persist)
                self.assertEqual(push.returncode==0,scenario!='lost_push',push.stdout+push.stderr)
                if scenario=='mismatched_budget':
                    (top/'ordinary-eod-budget-expected').write_text('f'*40+'\n')
                if scenario=='absent_expectation':
                    (top/'ordinary-eod-budget-expected').unlink()
                read=act(verify)
                passed=scenario in ('debit','no_op')
                self.assertEqual(read.returncode==0,passed or scenario=='absent_manifest',read.stdout+read.stderr)
                self.assertEqual(output.read_text() if output.exists() else '',
                    ('ordinary_eod_budget_durable=true\nordinary_eod_accounting_day=2026-11-30\n'
                     'ordinary_eod_compute_sha='+'a'*40+'\n') if passed else '')
                if scenario=='debit':
                    self.assertEqual(git(remote,'show','main:'+relative),budget.read_text().strip())
                if scenario in ('no_op','lost_push','absent_expectation'):
                    self.assertEqual(git(remote,'rev-parse','main'),baseline)
