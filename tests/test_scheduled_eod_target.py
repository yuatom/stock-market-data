import json
from datetime import datetime,timezone
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
import unittest
from scripts import market_data_collectors as C
from scripts.reviewed_equity_calendar import previous_eligible_eod_session

class ScheduledEod(unittest.TestCase):
    def test_store_progress_survives_missing_primary_credentials(self):
        config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
                    'twelve_data_daily':{'history_outputsize':500,'bootstrap_minimum_records':1}}}
        now=datetime(2026,11,30,12,5,tzinfo=timezone.utc)
        complete=dict(trade_date='2026-11-27',open='3',high='4',low='2',close='3',volume='10')
        def read(*args, **kwargs):
            if kwargs['symbol']=='BROKEN':
                raise C.MarketDataConflict('fixture corrupt')
            return ([complete] if kwargs['symbol']=='READY' else [], [])
        with TemporaryDirectory() as path, patch.dict(C.os.environ,{'TWELVE_DATA_API_KEY':''}), \
             patch.object(C,'_daily_universe',return_value=[('READY','etf'),('MISSING','etf'),('BROKEN','etf')]), \
             patch.object(C,'assert_legacy_basis'),patch.object(C,'_identity_effective_date',return_value=None), \
             patch.object(C,'read_affine_ordinary_daily_series',side_effect=read), \
             patch.object(C,'wait_for_twelve_budget') as wait,patch.object(C,'consume_twelve_credit') as debit, \
             patch.object(C,'fetch_twelve_daily') as fetch,patch.object(C,'_write_private_eod_diagnostic'):
            result=C.collect_previous_session_eod(trade_date='2026-11-30',store_root=Path(path),
                watchlist={},completeness={},config=config,access={},scheduled_target_guard=True,now_et=now)
        self.assertEqual(result['target_eod_session'],'2026-11-27')
        self.assertEqual(result['target_already_qualified_count'],1)
        self.assertEqual(result['target_eod_status'],'partial')
        self.assertEqual(result['target_eod_unqualified_count'],2)
        self.assertEqual(result['ordinary_input_price_states'],{
            'READY':'target_present','MISSING':'unverified','BROKEN':'unverified'})
        by_symbol={item['symbol']:item for item in result['failures']}
        self.assertEqual(by_symbol['MISSING'],{'symbol':'MISSING','reason':'primary_credential_unavailable'})
        self.assertEqual(by_symbol['BROKEN']['reason_code'],'stored_series_integrity_conflict')
        wait.assert_not_called()
        debit.assert_not_called()
        fetch.assert_not_called()

    def test_exhausted_primary_keeps_written_rows_and_checks_remaining_gaps(self):
        from scripts import market_data_store as S
        config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':1,'hard_credits_per_minute':8}},
                    'twelve_data_daily':{'history_outputsize':500,'bootstrap_minimum_records':1}}}
        today='2026-11-30'
        now=datetime(2026,11,30,12,5,tzinfo=timezone.utc)
        target='2026-11-27'
        final=dict(trade_date=target,open=3,high=4,low=2,close=3,volume=10)
        older=final|{'trade_date':'2026-11-25'}
        with TemporaryDirectory() as path, patch.dict(C.os.environ,{'TWELVE_DATA_API_KEY':'synthetic'}), \
             patch.object(C,'_daily_universe',return_value=[('FIRST','etf'),('GAP','etf'),('READY','etf'),('UNKNOWN','etf')]), \
             patch.object(C,'fetch_twelve_daily',return_value=[older,final]) as fetch:
            root=Path(path)
            for symbol,bar in (('FIRST',older),('GAP',older),('READY',final)):
                S.append_daily_bars(root,provider=C.TWELVE_PROVIDER,symbol=symbol,asset_class='etf',
                    bars=[bar],series_semantics='daily_regular_ohlcv',adjustment_semantics='provider_reported')
            result=C.collect_previous_session_eod(trade_date=today,store_root=root,watchlist={},
                completeness={},config=config,access={},scheduled_target_guard=True,now_et=now)
            self.assertEqual(S.read_daily_exact(root,provider=C.TWELVE_PROVIDER,symbol='FIRST',trade_date=target),final)
            self.assertEqual(result['ordinary_final_price_states'],
                {'FIRST':'target_present','GAP':'verified_gap','READY':'target_present','UNKNOWN':'unverified'})
            self.assertEqual(result['target_already_qualified_count'],1)
            self.assertEqual(result['target_eod_unqualified_count'],2)
            self.assertEqual(result['target_eod_status'],'partial')
            self.assertEqual({f['reason'] for f in result['failures']},{'primary_budget_unavailable'})
            self.assertEqual(C._load_budget_state(C._budget_path(root,today),today)['credits'],1)
            self.assertEqual(json.loads((root/result['result_state_path']).read_text())
                ['ordinary_final_price_states'],result['ordinary_final_price_states'])
            self.assertEqual(fetch.call_count,1)

    def test_direct_provider_429_closes_only_current_scheduled_primary_lane(self):
        from urllib.error import HTTPError
        from scripts import market_data_store as S
        day='2026-11-30'
        target='2026-11-27'
        now=datetime(2026,11,30,12,5,tzinfo=timezone.utc)
        config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':20,'hard_credits_per_minute':8}},
                  'twelve_data_daily':{'history_outputsize':10,'bootstrap_minimum_records':1,
                                       'overlap_revision_policy':'price_only_volume_blocked_v1'}}}
        access={'twelve_data_basic':{'base_url':'https://api.twelvedata.com','time_series_path':'/time_series',
                                    'interval_daily':'1day'},'http':{'timeout_seconds':2,'user_agent':'test'}}
        older=dict(trade_date='2026-11-25',open=3,high=4,low=2,close=3,volume=10)
        row=dict(datetime=target,open='3',high='4',low='2',close='3',volume='10')
        class Response:
            status=200
            headers={'content-type':'application/json'}
            def __init__(self,url,payload):
                self.url=url; self.raw=json.dumps(payload).encode()
            def geturl(self): return self.url
            def read(self): return self.raw
            def __enter__(self): return self
            def __exit__(self,*_): pass
        for failure in ('http','json','402','foreign_http','foreign_json','duplicate_json'):
            with self.subTest(failure=failure), TemporaryDirectory() as path:
                class Opener:
                    calls=[]
                    def open(self,request,**kwargs):
                        self.calls.append(request.full_url)
                        if len(self.calls)!=2:
                            return Response(request.full_url,{'values':[row]})
                        if failure in ('http','foreign_http'):
                            url=request.full_url if failure=='http' else 'https://example.invalid/'
                            raise HTTPError(url,429,'not for output',{},None)
                        url='https://example.invalid/' if failure=='foreign_json' else request.full_url
                        response=Response(url,{'status':'error','code':402 if failure=='402' else 429,
                                              'message':'fixture rejection'})
                        if failure=='duplicate_json':
                            response.raw=b'{"status":"error","code":402,"code":429}'
                        return response
                root=Path(path)
                for symbol in ('FIRST','SECOND','THIRD'):
                    S.append_daily_bars(root,provider=C.TWELVE_PROVIDER,symbol=symbol,asset_class='etf',
                        bars=[older],series_semantics='daily_regular_ohlcv',adjustment_semantics='provider_reported')
                with patch.dict(C.os.environ,{'TWELVE_DATA_API_KEY':'synthetic'}), \
                     patch.object(C,'_daily_universe',return_value=[(x,'etf') for x in ('FIRST','SECOND','THIRD','UNKNOWN')]), \
                     patch.object(C.urllib.request,'build_opener',return_value=Opener()):
                    result=C.collect_previous_session_eod(trade_date=day,store_root=root,watchlist={},
                        completeness={},config=config,access=access,scheduled_target_guard=True,now_et=now)
                self.assertEqual(S.read_daily_exact(root,provider=C.TWELVE_PROVIDER,symbol='FIRST',trade_date=target)['close'],3)
                if failure not in ('http','json'):
                    self.assertEqual(len(Opener.calls),4)
                    self.assertIs(result['primary_budget_unavailable'],False)
                    continue
                self.assertEqual(len(Opener.calls),2)
                self.assertIs(result['primary_budget_unavailable'],True)
                self.assertEqual(result['ordinary_final_price_states'],
                    {'FIRST':'target_present','SECOND':'verified_gap','THIRD':'verified_gap','UNKNOWN':'unverified'})
                self.assertEqual({x['reason'] for x in result['failures']},{'primary_rate_limited'})
                self.assertEqual(C._load_budget_state(C._budget_path(root,day),day)['credits'],2)

    def test_legacy_missing_primary_credentials_still_returns_without_store_read(self):
        config={'collector':{'twelve_data_daily':{}}}
        with patch.dict(C.os.environ,{'TWELVE_DATA_API_KEY':''}), \
             patch.object(C,'_daily_universe',side_effect=AssertionError('unexpected read')):
            result=C.collect_previous_session_eod(trade_date='2026-11-30',store_root=Path('/unused'),
                watchlist={},completeness={},config=config,access={})
        self.assertEqual(result['status'],'secret_missing')

    def test_friday_to_monday_and_calendar_failure(self):
        self.assertEqual(previous_eligible_eod_session('2026-11-30'),'2026-11-27')
        self.assertIsNone(previous_eligible_eod_session('2026-11-26'))
        self.assertEqual(previous_eligible_eod_session('2027-01-04'),'2026-12-31')
        self.assertIsNone(previous_eligible_eod_session('2028-01-04'))

    def test_qualified_target_skips_before_debit_and_stale_is_partial(self):
        config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
                    'twelve_data_daily':{'history_outputsize':500,'bootstrap_minimum_records':1}}}
        now=datetime(2026,11,30,12,5,tzinfo=timezone.utc)
        complete=dict(trade_date='2026-11-27',open='3',high='4',low='2',close='3',volume='10')
        stale=complete|{'trade_date':'2026-11-25'}
        with TemporaryDirectory() as path, patch.dict(C.os.environ,{'TWELVE_DATA_API_KEY':'synthetic'}), \
             patch.object(C,'_daily_universe',return_value=[('READY','etf'),('MISSING','etf'),('SOXX','etf')]), \
             patch.object(C,'_load_daily_basis_owner',return_value={'SOXX':'OWNED_IMMUTABLE_DAILY'}), \
             patch.object(C,'assert_legacy_basis'),patch.object(C,'_identity_effective_date',return_value=None), \
             patch.object(C,'read_affine_ordinary_daily_series',side_effect=lambda *args,**kw:([complete] if kw['symbol']=='READY' else [stale],[])), \
             patch.object(C,'_series_index_path',return_value=Path(path)), \
             patch.object(C,'wait_for_twelve_budget') as wait,patch.object(C,'consume_twelve_credit') as debit, \
             patch.object(C,'fetch_twelve_daily',return_value=[stale]) as fetch, \
             patch.object(C,'append_daily_bars') as append,patch.object(C,'_write_private_eod_diagnostic'):
            result=C.collect_previous_session_eod(trade_date='2026-11-30',store_root=Path(path),
                     watchlist={},completeness={},config=config,access={},scheduled_target_guard=True,now_et=now)
        self.assertEqual(result['target_eod_session'],'2026-11-27')
        self.assertEqual(result['accounting_et_date'],'2026-11-30')
        self.assertEqual(result['target_already_qualified_count'],1)
        self.assertEqual(result['status'],'partial')
        self.assertEqual(result['target_eod_status'],'partial')
        self.assertEqual(result['ordinary_input_price_states'],{
            'READY':'target_present','MISSING':'verified_gap'})
        self.assertEqual(result['failures'],[{'symbol':'MISSING','reason':'target_eod_session_missing'}])
        self.assertEqual(wait.call_count,1)
        self.assertEqual(debit.call_args.args[1],'2026-11-30')
        self.assertEqual(fetch.call_args.args[0],'MISSING')
        append.assert_not_called()

    def test_ordinary_price_input_state_distinguishes_gap_from_unverified_store(self):
        date='2026-11-27'
        bar=dict(trade_date=date,open='3',high='4',low='2',close='3')
        old=bar|{'trade_date':'2026-11-25'}
        for rows,expected in (
                ([bar],'target_present'),([old],'verified_gap'),([],'unverified'),
                ([bar|{'close':'bad'}],'unverified'),([bar,bar],'unverified'),
                ([old|{'low':'5'}],'unverified'),
                ([bar|{'trade_date':'2026-11-30'}],'unverified')):
            with self.subTest(rows=rows):
                self.assertEqual(C.ordinary_input_price_state(rows,date),expected)

    def test_no_volume_requires_exact_blocked_lineage_and_manual_not_skipped(self):
        config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
                    'twelve_data_daily':{'history_outputsize':500,'bootstrap_minimum_records':1}}}
        now=datetime(2026,11,30,12,5,tzinfo=timezone.utc)
        complete=dict(trade_date='2026-11-27',open='3',high='4',low='2',close='3')
        for mark,scheduled,should_skip in ((True,True,True),(False,True,False),(True,False,False)):
            with self.subTest(mark=mark,scheduled=scheduled), TemporaryDirectory() as path, \
                 patch.dict(C.os.environ,{'TWELVE_DATA_API_KEY':'synthetic'}), \
                 patch.object(C,'_daily_universe',return_value=[('READY','etf')]), \
                 patch.object(C,'_load_daily_basis_owner',return_value={}),patch.object(C,'assert_legacy_basis'), \
                 patch.object(C,'_identity_effective_date',return_value=None), \
                 patch.object(C,'read_affine_ordinary_daily_series',return_value=([complete],[{'start':0,'end':0,'volume_policy':'BLOCKED_UNRESOLVED'}] if mark else [])), \
                 patch.object(C,'wait_for_twelve_budget'),patch.object(C,'consume_twelve_credit') as debit, \
                 patch.object(C,'fetch_twelve_daily',return_value=[]) as fetch, \
                 patch.object(C,'_write_private_eod_diagnostic'):
                index=Path(path)/'_index.json'
                index.write_text('{"lineage_segments":[{"start":0,"end":0,"volume_policy":"BLOCKED_UNRESOLVED"}]}' if mark else '{}')
                with patch.object(C,'_series_index_path',return_value=index):
                    C.collect_previous_session_eod(trade_date='2026-11-30',store_root=Path(path),
                        watchlist={},completeness={},config=config,access={},scheduled_target_guard=scheduled,now_et=now)
                self.assertEqual(fetch.call_count,0 if should_skip else 1)
                self.assertEqual(debit.call_count,0 if should_skip else 1)

    def test_workflow_flag_only_on_existing_eod_schedule(self):
        import yaml
        wf=Path(__file__).resolve().parents[1]/'.github/workflows/market-data-collector-runtime.yml'
        steps=yaml.safe_load(wf.read_text())['jobs']['collect']['steps']
        selected=next(s for s in steps if s.get('name','').startswith('Collect qualified facts'))
        self.assertIn("inputs.trigger_kind == 'schedule' && inputs.schedule == '5 7 * * 1-5'",selected['env']['SCHEDULED_ORDINARY_EOD'])
        self.assertIn('extra+=(--scheduled-eod-target-guard)',selected['run'])

    def test_missing_primary_cannot_release_scheduled_native_lane(self):
        import os
        import subprocess
        import yaml
        root=Path(__file__).resolve().parents[1]
        w=yaml.safe_load((root/'.github/workflows/market-data-collector-runtime.yml').read_text())
        durable=next(s for s in w['jobs']['collect']['steps'] if s.get('id')=='durable_publication')
        self.assertIn("secrets.TWELVE_DATA_API_KEY != ''",durable['env']['PRIMARY_CREDENTIAL_PRESENT'])
        shell=durable['run']
        output_gate=next(line for line in shell.splitlines() if 'PRIMARY_CREDENTIAL_PRESENT' in line)
        self.assertIn('SCHEDULED_ORDINARY_EOD',output_gate)
        self.assertIn('PUBLICATION_MANIFEST_PATH',output_gate)
        self.assertIn('== \'true\'',output_gate)
        self.assertIn('steps.ordinary_collect.outputs.ordinary_primary_budget_open',durable['env']['ORDINARY_PRIMARY_BUDGET_OPEN'])
        self.assertIn('ORDINARY_PRIMARY_BUDGET_OPEN',output_gate)
        self.assertEqual(shell.count("ordinary_eod_budget_durable=true"),1)
        self.assertLess(shell.index(output_gate),shell.index("ordinary_eod_budget_durable=true"))
        for scheduled,manifest,key,budget,expected in (
                ('true','manifest','false','true',''),('true','manifest','','true',''),
                ('false','manifest','true','true',''),('true','','true','true',''),
                ('true','manifest','true','false',''),('true','manifest','true','',''),
                ('true','manifest','true','true','ready')):
            with self.subTest(scheduled=scheduled, manifest=manifest, key_present=key):
                env=os.environ|{'SCHEDULED_ORDINARY_EOD':scheduled,
                    'PUBLICATION_MANIFEST_PATH':manifest,'PRIMARY_CREDENTIAL_PRESENT':key,
                    'ORDINARY_PRIMARY_BUDGET_OPEN':budget}
                self.assertEqual(subprocess.check_output(['bash','-c',output_gate+'\nprintf ready\nfi'],
                    env=env,text=True),expected)

    def test_hosted_secret_preflight_only_allows_ordinary_schedule_without_primary(self):
        import os
        import subprocess
        import yaml
        root=Path(__file__).resolve().parents[1]
        w=yaml.safe_load((root/'.github/workflows/market-data-collector-runtime.yml').read_text())
        preflight=next(s for s in w['jobs']['collect']['steps'] if s.get('name')=='Verify required secrets')
        for mode,scheduled,store,key,expected in (
                ('previous_session_eod','true','fixture','','0'),
                ('previous_session_eod','true','','','1'),
                ('previous_session_eod','false','fixture','','1'),
                ('previous_session_eod','false','fixture','fixture','0'),
                ('daily_basis_only','false','fixture','','1'),
                ('historical_context_repair','true','fixture','','1'),
                ('premarket','false','fixture','','0'),
                ('premarket','false','','','1')):
            with self.subTest(mode=mode, scheduled=scheduled, store=bool(store), key=bool(key)):
                env=os.environ|{'MODE':mode,'STORE_TOKEN':store,'TWELVE_KEY':key,
                    'SCHEDULED_ORDINARY_EOD':scheduled}
                completed=subprocess.run(['bash','-c',preflight['run']],env=env,capture_output=True,text=True)
                self.assertEqual(completed.returncode,int(expected),completed.stderr)
        gate=preflight['env']['SCHEDULED_ORDINARY_EOD']
        durable=next(s for s in w['jobs']['collect']['steps'] if s.get('id')=='durable_publication')
        primary_gate=durable['env']['SCHEDULED_ORDINARY_EOD']
        # PRE catch-up can reach Store without a primary key, but may not
        # release the standalone native scheduled fan-out.
        self.assertEqual(gate, primary_gate.removesuffix(' }}') +
                         " || inputs.trigger_kind == 'ordinary_pre_catchup' }}")

    def test_self_consistent_wrong_series_never_counts_as_qualified(self):
        import shutil, subprocess
        from scripts import market_data_store as S
        config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
                    'twelve_data_daily':{'history_outputsize':500,'bootstrap_minimum_records':1}}}
        now=datetime(2026,11,30,12,5,tzinfo=timezone.utc)
        with TemporaryDirectory() as scratch:
            root=Path(scratch)
            S.append_daily_bars(root,provider=C.TWELVE_PROVIDER,symbol='OTHER',asset_class='etf',
                bars=[dict(trade_date='2026-11-27',open=3,high=4,low=2,close=3,volume=6)],
                series_semantics='daily_regular_ohlcv',adjustment_semantics='provider_reported')
            series=root/'series'/'daily'/C.TWELVE_PROVIDER
            shutil.copytree(series/'OTHER',series/'READY')
            def git(*args):
                return subprocess.check_output(['git','-C',scratch,'-c','user.name=Test',
                    '-c','user.email=test@example.invalid',*args])
            git('init','-q');git('add','.');git('commit','-qm','Synthetic retained wrong series')
            self.assertEqual(S.read_daily_exact(root,provider=C.TWELVE_PROVIDER,symbol='READY',
                trade_date='2026-11-27')['close'],3)
            with patch.dict(C.os.environ,{'TWELVE_DATA_API_KEY':'synthetic'}), \
                 patch.object(C,'_daily_universe',return_value=[('READY','etf')]), \
                 patch.object(C,'wait_for_twelve_budget') as wait,patch.object(C,'consume_twelve_credit') as debit, \
                 patch.object(C,'fetch_twelve_daily') as fetch,patch.object(C,'_write_private_eod_diagnostic'):
                result=C.collect_previous_session_eod(trade_date='2026-11-30',store_root=root,
                    watchlist={},completeness={},config=config,access={},scheduled_target_guard=True,now_et=now)
            self.assertEqual(result['target_already_qualified_count'],0)
            self.assertEqual(result['target_eod_unqualified_count'],1)
            self.assertEqual(result['target_eod_status'],'partial')
            self.assertIn('stored_series_integrity_conflict',str(result['failures']))
            self.assertEqual(git('status','--porcelain'),b'')
            for call in (wait,debit,fetch):call.assert_not_called()
