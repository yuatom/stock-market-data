from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import yaml

from scripts import market_data_collectors as C

ROOT=Path(__file__).resolve().parents[1]
NOW=datetime(2026,11,30,12,5,tzinfo=timezone.utc)
CONFIG={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
                     'twelve_data_daily':{'history_outputsize':500,'bootstrap_minimum_records':1}}}


class EodNativePartition(TestCase):
    def test_true_eod_entry_never_reads_optional_owner_or_touches_native_symbol(self):
        with TemporaryDirectory() as scratch, patch.dict(C.os.environ, {
                'TWELVE_DATA_API_KEY':'synthetic','DAILY_BASIS_DELEGATION_FILE':'not-a-receipt',
                'DAILY_BASIS_GRANT_COMMITMENT':'stale'}), \
                patch.object(C,'_daily_universe',return_value=[('SPY','etf'),('SOXX','etf')]), \
                patch.object(C,'_load_daily_basis_owner',side_effect=AssertionError('native coupling')) as owner, \
                patch.object(C,'assert_legacy_basis') as assert_basis, \
                patch.object(C,'read_affine_ordinary_daily_series',return_value=([],[])) as read, \
                patch.object(C,'wait_for_twelve_budget') as wait, \
                patch.object(C,'consume_twelve_credit') as debit, \
                patch.object(C,'fetch_twelve_daily',return_value=[]) as fetch, \
                patch.object(C,'_write_private_eod_diagnostic'):
            out=C.collect_previous_session_eod(trade_date='2026-11-30',store_root=Path(scratch),
                watchlist={},completeness={},config=CONFIG,access={},scheduled_target_guard=True,now_et=NOW)
        owner.assert_not_called()
        self.assertEqual(out['symbols_requested'],1)
        self.assertEqual(out['daily_native_symbols_excluded'],['SOXX'])
        self.assertNotIn('delegated_daily_symbols',out)
        for mock in (assert_basis,read): self.assertEqual(mock.call_args.kwargs['symbol'],'SPY')
        self.assertEqual((wait.call_count,debit.call_count,fetch.call_count),(1,1,1))
        self.assertEqual(fetch.call_args.args[0],'SPY')

    def test_native_catalog_or_absence_cannot_change_ordinary_partition(self):
        for native in ('absent','malformed'):
            with self.subTest(native=native),TemporaryDirectory() as scratch, \
                    patch.dict(C.os.environ,{'TWELVE_DATA_API_KEY':'synthetic'}), \
                    patch.object(C,'_daily_universe',return_value=[('SOXX','etf')]), \
                    patch.object(C,'wait_for_twelve_budget') as wait, \
                    patch.object(C,'consume_twelve_credit') as debit, \
                    patch.object(C,'fetch_twelve_daily') as fetch, \
                    patch.object(C,'_write_private_eod_diagnostic'):
                root=Path(scratch)
                if native=='malformed':
                    p=root/'series-active/daily/twelve_data_basic/SOXX.json';p.parent.mkdir(parents=True)
                    p.write_text('invalid native catalog')
                out=C.collect_previous_session_eod(trade_date='2026-11-30',store_root=root,
                    watchlist={},completeness={},config=CONFIG,access={},scheduled_target_guard=True,now_et=NOW)
                self.assertEqual(out['symbols_requested'],0)
                self.assertEqual(out['daily_native_symbols_excluded'],['SOXX'])
                for fn in (wait,debit,fetch):fn.assert_not_called()

    def test_workflow_standalone_native_keeps_same_lock_and_requires_durable_ordinary_ledger(self):
        caller=yaml.safe_load((ROOT/'.github/workflows/market-data-collector.yml').read_text())
        native=caller['jobs']['native_daily_basis']
        self.assertEqual(native['needs'],'run')
        self.assertIn("needs.run.result == 'success'",native['if'])
        self.assertIn("needs.run.outputs.ordinary_eod_budget_durable == 'true'",native['if'])
        self.assertNotIn('always()',native['if'])
        self.assertIn("github.event.schedule == '5 7 * * 1-5'",native['if'])
        self.assertIn("vars.DAILY_BASIS_GRANT_COMMITMENT != ''",native['if'])
        self.assertEqual(native['uses'],caller['jobs']['run']['uses'])
        self.assertEqual(native['with']['scheduled_native_basis_only'],True)
        for field in ('ordinary_eod_accounting_day', 'ordinary_eod_compute_sha'):
            self.assertEqual(native['with'][field], '${{ needs.run.outputs.'+field+' }}')
        runtime=yaml.safe_load((ROOT/native['uses']).read_text())
        self.assertEqual(runtime['concurrency']['group'],'market-data-collector')
        self.assertFalse(runtime['concurrency']['cancel-in-progress'])
        steps=runtime['jobs']['collect']['steps']
        owner=next(s for s in steps if s.get('id')=='daily_basis_owner')
        self.assertEqual(owner['if'],"steps.invocation.outputs.native_basis_only == 'true'")
        self.assertFalse(any('continue-on-error' in s for s in steps))
        self.assertFalse(any('Materialize verified daily Store base'==s.get('name') for s in steps))
        ordinary=next(s for s in steps if s.get('name')=='Collect qualified facts into private Store checkout')
        self.assertNotIn('DAILY_BASIS_DELEGATION_FILE',ordinary['env'])
        self.assertNotIn('DAILY_BASIS_GRANT_COMMITMENT',ordinary['env'])

    def test_actual_resolver_rejects_mixed_or_non_nominal_native_and_has_no_ordinary_pin(self):
        import datetime as clockmod
        import os
        from subprocess import check_output
        runtime=yaml.safe_load((ROOT/'.github/workflows/market-data-collector-runtime.yml').read_text())
        script=next(s['run'] for s in runtime['jobs']['collect']['steps'] if s.get('id')=='invocation')
        class Clock(datetime):
            instant=NOW
            @classmethod
            def now(cls,tz=None):
                return cls.instant.astimezone(tz)
        with TemporaryDirectory() as scratch:
            env=dict(EVENT_NAME='schedule',EVENT_SCHEDULE='5 7 * * 1-5',SCHEDULED_NATIVE_BASIS_ONLY='true',
                GITHUB_OUTPUT=scratch+'/github-results',RUNNER_TEMP=scratch,
                ORDINARY_EOD_ACCOUNTING_DAY='2026-11-30',ORDINARY_EOD_COMPUTE_SHA='a'*40)
            def run(e,t=NOW):
                Clock.instant=t
                with patch.dict(os.environ,e,clear=True),patch.object(clockmod,'datetime',Clock), \
                    patch('subprocess.check_output',return_value='a'*40) as command,patch('builtins.print'):
                    exec(compile(script,'<actual runtime resolver>','exec'),{})
                command.assert_called_once_with(['git','-C','compute','rev-parse','HEAD'],text=True)
            run(env)
            run(env | {'EVENT_SCHEDULE':'5 12 * * 1-5', 'VERIFIED_ORDINARY_UTC_TRANSPORT':'true'})
            run(env | {'EVENT_SCHEDULE':'5 11 * * 1-5', 'VERIFIED_ORDINARY_UTC_TRANSPORT':'true',
                       'ORDINARY_EOD_ACCOUNTING_DAY':'2026-07-06'}, datetime(2026,7,6,11,6,tzinfo=timezone.utc))
            with self.assertRaisesRegex(SystemExit, 'UNAUTHENTICATED_ORDINARY_UTC_TRANSPORT'):
                run(env | {'EVENT_SCHEDULE':'5 12 * * 1-5'})
            outputs=Path(env['GITHUB_OUTPUT']).read_text()
            self.assertIn('native_basis_only=true\n',outputs)
            self.assertIn('mode=previous_session_eod\n',outputs)
            self.assertFalse((Path(scratch)/'market-data-store-input-sha').exists())
            for change,t in (({'EVENT_NAME':'workflow_dispatch'},NOW),
                             ({'EVENT_SCHEDULE':'10 7 * * 1-5'},NOW),
                             ({'MANUAL_TRADE_DATE':'2026-11-30'},NOW),
                             ({'ORDINARY_EOD_ACCOUNTING_DAY':'2026-11-27'},NOW),
                             ({'ORDINARY_EOD_COMPUTE_SHA':'b'*40},NOW),
                             ({},datetime(2026,12,1,12,5,tzinfo=timezone.utc)),
                             ({},datetime(2026,11,30,5,10,tzinfo=timezone.utc))):
                with self.assertRaises(SystemExit):run(env|change,t)

    def test_actual_manual_resolver_preserves_configured_commitment_hold(self):
        import os
        workflow=yaml.safe_load((ROOT/'.github/workflows/market-data-collector-runtime.yml').read_text())
        resolver=next(s for s in workflow['jobs']['collect']['steps'] if s.get('id')=='invocation')
        with TemporaryDirectory() as scratch:
            env=dict(EVENT_NAME='workflow_dispatch',MANUAL_MODE='previous_session_eod',
                     MANUAL_TRADE_DATE='2026-11-30',NATIVE_COMMITMENT_CONFIGURED='true',
                     GITHUB_OUTPUT=scratch+'/github-results',RUNNER_TEMP=scratch)
            def run(e):
                with patch.dict(os.environ,e,clear=True), \
                     patch('subprocess.check_output',return_value='a'*40),patch('builtins.print'):
                    exec(compile(resolver['run'],'<actual runtime resolver>','exec'),{})
            with self.assertRaisesRegex(SystemExit,'MANUAL_EOD_NATIVE_COMMITMENT_REQUIRES_BASIS_ONLY'):
                run(env)
            output=Path(env['GITHUB_OUTPUT'])
            self.assertFalse(output.exists())
            run(env|{'NATIVE_COMMITMENT_CONFIGURED':'false'})
            self.assertIn('mode=previous_session_eod',output.read_text())
            output.unlink()
            run(env|{'MANUAL_MODE':'daily_basis_only','MANUAL_TRADE_DATE':''})
            self.assertIn('native_basis_only=true',output.read_text())
            self.assertIn("vars.DAILY_BASIS_GRANT_COMMITMENT != ''",
                          resolver['env']['NATIVE_COMMITMENT_CONFIGURED'])

    def test_native_route_uses_real_scheduled_event_and_original_owner_identity(self):
        from scripts import run_daily_basis_route as H
        sha='a'*40
        actor=dict(id=10399225,login='yuatom')
        env=dict(DAILY_BASIS_MODE='scheduled_native_basis_only',GITHUB_ACTIONS='true',
            GITHUB_REPOSITORY=H.COMPUTE,GITHUB_SHA=sha,GITHUB_REF='refs/heads/main',GITHUB_EVENT_NAME='schedule',
            GITHUB_RUN_ATTEMPT='1',GITHUB_ACTOR='yuatom',GITHUB_TRIGGERING_ACTOR='yuatom',GITHUB_JOB='collect',
            DAILY_BASIS_TRIGGER_KIND='schedule',DAILY_BASIS_SCHEDULE='5 7 * * 1-5',
            GITHUB_WORKFLOW_REF=H.COMPUTE+'/'+H.CALLER+'@refs/heads/main',GITHUB_RUN_ID='42')
        run=dict(id=42,workflow_id=123,path=H.CALLER,head_sha=sha,event='schedule',run_attempt=1,
            head_branch='main',status='in_progress',repository={'full_name':H.COMPUTE},
            head_repository={'full_name':H.COMPUTE},actor=actor,triggering_actor=actor)
        authority=dict(runtime_workflow_id=123,owner_id=10399225)
        def check(e,r):
            H.validate_runtime_surface(e,authority,r,compute_sha=sha,trade_date='2026-11-30')
        self.assertEqual(H.owner_event(env),('schedule','5 7 * * 1-5'))
        check(env,run)
        for mutate in ({'GITHUB_JOB':'native_daily_basis'},{'DAILY_BASIS_MODE':'daily_basis_only'},
            {'DAILY_BASIS_MODE':'unknown'},{'GITHUB_RUN_ATTEMPT':'2'},{'DAILY_BASIS_SCHEDULE':'20 7 * * 1-5'}):
            with self.subTest(mutate=mutate),self.assertRaises(H.HostedDailyError):
                check(env|mutate,run)
        for mutate in ({'event':'workflow_dispatch'},{'path':'.github/workflows/other.yml'},
                       {'triggering_actor':dict(actor,id=1)}):
            with self.subTest(mutate=mutate),self.assertRaises(H.HostedDailyError):
                check(env,run|mutate)
