"""Normal EOD receipt locates a private price candidate even when old rows conflict."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
from scripts.retained_eod_locator import retained_packet
import tempfile
import unittest
from unittest.mock import patch
from scripts import market_data_collectors as c
from scripts.build_store_publication_manifest import build_manifest

class NormalEodLocator(unittest.TestCase):
    def test_normal_run_locates_same_packet_no_extra_call_and_keeps_history(self):
        with tempfile.TemporaryDirectory() as work:
            p = Path(work)
            data = p/'data/market-data'; data.mkdir(parents=True)
            subprocess.run(['git','init','-q',p],check=True)
            old = dict(trade_date='2026-11-19', open=10., high=12., low=9., close=11., volume=100.)
            new = [dict(old,open=10.25),dict(old,trade_date='2026-11-23')]
            c.append_daily_bars(data,provider=c.TWELVE_PROVIDER,symbol='ABC',asset_class='stocks',
                               bars=[old],series_semantics='daily_regular_ohlcv',adjustment_semantics='provider_reported')
            subprocess.run(['git','-C',p,'add','data'],check=True)
            subprocess.run(['git','-C',p,'-c','user.name=fixture','-c','user.email=none@example.invalid',
                            'commit','-qm','fixture'],check=True)
            config = {'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
                 'twelve_data_daily':{'history_outputsize':64,'bootstrap_minimum_records':1,'overlap_revision_policy':'price_only_volume_blocked_v1'}}}
            env = {'TWELVE_DATA_API_KEY':'fixture','MARKET_DATA_STORE_INPUT_SHA':'1'*40,'MARKET_DATA_COMPUTE_SHA':'2'*40,
                   'GITHUB_RUN_ID':'999','GITHUB_RUN_ATTEMPT':'1','GITHUB_EVENT_NAME':'schedule','GITHUB_REPOSITORY':'yuatom/stock-market-data'}
            with (patch.dict(os.environ,env,clear=False),patch.object(c,'wait_for_twelve_budget'),
                  patch.object(c,'consume_twelve_credit') as debit,patch.object(c,'fetch_twelve_daily',return_value=new) as fetch,
                  patch.object(c,'_daily_universe',return_value=[('ABC','stocks')]),
                  patch.object(c,'_load_daily_basis_owner',return_value={}),patch.object(c,'_conflict_record',return_value={})):
                result=c.collect_previous_session_eod(trade_date='2026-11-24',store_root=data,watchlist={},
                                                       completeness={},config=config,access={})
            self.assertEqual((fetch.call_count,debit.call_count),(1,1))
            self.assertEqual(result['failures'][0]['reason_code'],'historical_provider_revision')
            self.assertEqual(c.read_daily_series(data,provider=c.TWELVE_PROVIDER,symbol='ABC'),[old])
            diag=json.loads((data/result['result_state_path']).read_bytes())
            candidates=diag['retained_price_packet_candidates']
            self.assertEqual(set(candidates),{'ABC'})
            packet=candidates['ABC']
            raw=(data/packet).read_bytes()
            self.assertTrue(packet.endswith('price-only-'+hashlib.sha256(raw).hexdigest()+'.json'))
            self.assertEqual(json.loads(raw)['records'],new)
            self.assertNotIn('retained_price_packet_candidates',result)
            out=p/'collector-result';out.write_text(json.dumps(result)+'\n')
            kwargs=dict(store_root=data,result_file=out,request_id='',trade_date='2026-11-24',stage='previous_session_eod')
            m=build_manifest(**kwargs)
            manifest=json.loads(m.read_bytes())
            self.assertIn(packet,{x['path'] for x in manifest['required_outputs']})
            # Publish the exact producer bytes into a detached local fixture;
            # the independent reader sees only immutable Git, never this working tree.
            detached=p/'paired-reader'
            subprocess.run(['git','clone','-q','--no-hardlinks',str(p),str(detached)],check=True)
            manifest_relative=m.relative_to(data.resolve()).as_posix()
            for relative in (packet,result['result_state_path'],manifest_relative):
                leaf=detached/'data/market-data'/relative
                leaf.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(data/relative,leaf)
            def paired_git(*args):
                return subprocess.check_output(['git','-C',str(detached),'-c','user.name=fixture',
                    '-c','user.email=none@example.invalid',*args],text=True).strip()
            paired_git('add','data'); paired_git('commit','-qm','retain original producer packet')
            exact=paired_git('rev-parse','HEAD')
            paired_git('tag','market-data-read/'+exact,exact)
            args=dict(repo=detached,commit=exact,manifest=manifest_relative,diagnostic=result['result_state_path'],
                      execution_day='2026-11-24',symbol='ABC')
            with patch.object(c,'fetch_twelve_daily',side_effect=AssertionError('reader provider call')) as read_fetch, \
                 patch.object(c,'consume_twelve_credit',side_effect=AssertionError('reader budget debit')) as read_debit:
                self.assertEqual(retained_packet(**args,session='2026-11-23'),new[1])
                self.assertIsNone(retained_packet(**args,session='2026-11-22'))
                read_fetch.assert_not_called();read_debit.assert_not_called()
            self.assertEqual(paired_git('status','--porcelain'),'')
            self.assertEqual(c.read_daily_series(detached/'data/market-data',provider=c.TWELVE_PROVIDER,symbol='ABC'),[old])
            m.unlink()
            good=data/'healthy.json';good.write_text('valid separate production output')
            dp=data/result['result_state_path']
            bad_digest='collector-state/2026-11/price-only-'+'e'*64+'.json'
            (data/bad_digest).write_bytes(raw)
            parser_traps = []
            for wire in (
                b'[' * 10_000 + b'0' + b']' * 10_000,
                b'{"value":' + b'9' * 5_000 + b'}',
            ):
                trap='collector-state/2026-11/price-only-'+hashlib.sha256(wire).hexdigest()+'.json'
                (data/trap).write_bytes(wire)
                parser_traps.append(trap)
            for candidate in ({'WRONG':packet}, {'ABC':packet,'MISSING':packet.replace('price-only-', 'price-only-0',1)[:-1]},
                              {'ABC':'collector-state/2026-11/price-only-'+'f'*64+'.json'},
                              {'ABC':bad_digest},
                              *({'ABC':path} for path in parser_traps),
                              {f'S{i}':packet for i in range(201)}, [], {'ABC':'../../outside'}):
                with self.subTest(candidate_type=type(candidate),size=len(candidate)):
                    bad=dict(diag,retained_price_packet_candidates=candidate)
                    dp.write_text(json.dumps(bad))
                    m=build_manifest(**kwargs)
                    published=json.loads(m.read_bytes())
                    current=json.loads(dp.read_bytes())
                    self.assertIn('healthy.json',{x['path'] for x in published['required_outputs']})
                    self.assertEqual(current['conflicts'],diag['conflicts'])
                    self.assertNotIn('WRONG',current.get('retained_price_packet_candidates',{}))
                    self.assertEqual(current.get('retained_price_packet_candidates'),
                                     {'ABC':packet} if isinstance(candidate,dict) and 'MISSING' in candidate else None)
                    self.assertEqual(current.get('retained_price_packet_locator_status'),'partial_or_unavailable')
                    m.unlink()

            # A path from a previous commit is not a same-run postimage, even
            # if its bytes happen to be a well-formed provider packet.
            subprocess.run(['git','-C',p,'add',str((data/packet).relative_to(p))],check=True)
            subprocess.run(['git','-C',p,'-c','user.name=fixture','-c','user.email=none@example.invalid',
                            'commit','-qm','prior retained packet'],check=True)
            dp.write_text(json.dumps(diag))
            m=build_manifest(**kwargs)
            now=json.loads(dp.read_bytes())
            self.assertNotIn('retained_price_packet_candidates',now)
            self.assertIn('healthy.json',{x['path'] for x in json.loads(m.read_bytes())['required_outputs']})

    def test_existing_same_day_packet_is_only_reused_when_exact(self):
        for existing in ('identical', 'different', 'symlink', 'swapped_after_open'):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as work:
                data = Path(work) / 'data/market-data'
                data.mkdir(parents=True)
                old = dict(trade_date='2026-11-19', open=10., high=12., low=9., close=11., volume=100.)
                new = dict(old, trade_date='2026-11-23')
                c.append_daily_bars(data, provider=c.TWELVE_PROVIDER, symbol='ABC', asset_class='stocks',
                                   bars=[old], series_semantics='daily_regular_ohlcv',
                                   adjustment_semantics='provider_reported')
                raw = c.canonical_bytes(dict(schema_version=1, kind='normalized_daily_price_only_evidence',
                    symbol='ABC', execution_day='2026-11-24', records=[new], volume_policy='BLOCKED_UNRESOLVED'))
                target = data / 'collector-state' / '2026-11' / ('price-only-' + hashlib.sha256(raw).hexdigest() + '.json')
                target.parent.mkdir(parents=True)
                before = raw if existing != 'different' else b'!' + raw[1:]
                if existing == 'symlink':
                    ordinary_file = Path(work) / 'unrelated'
                    ordinary_file.write_bytes(before)
                    target.symlink_to(ordinary_file)
                else:
                    target.write_bytes(before)
                inode = target.lstat().st_ino
                real_open = os.open

                def swap_after_open(path, flags, *args, **kwargs):
                    fd = real_open(path, flags, *args, **kwargs)
                    if existing == 'swapped_after_open' and Path(path).name == target.name and not flags & os.O_CREAT:
                        target.rename(target.with_suffix('.original'))
                        target.write_bytes(b'!' + raw[1:])
                    return fd
                config = {'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200, 'hard_credits_per_minute':8}},
                    'twelve_data_daily':{'history_outputsize':64,'bootstrap_minimum_records':1,
                        'overlap_revision_policy':'price_only_volume_blocked_v1'}}}
                env = {'TWELVE_DATA_API_KEY':'fixture','MARKET_DATA_STORE_INPUT_SHA':'1'*40,'MARKET_DATA_COMPUTE_SHA':'2'*40}
                with (patch.dict(os.environ,env),patch.object(c,'wait_for_twelve_budget'),
                      patch.object(c,'consume_twelve_credit') as debit,patch.object(c,'fetch_twelve_daily',return_value=[new]) as fetch,
                      patch.object(c,'_daily_universe',return_value=[('ABC','stocks')]),
                      patch.object(c,'_load_daily_basis_owner',return_value={}),
                      patch.object(c.os,'open',side_effect=swap_after_open)):
                    result=c.collect_previous_session_eod(trade_date='2026-11-24',store_root=data,watchlist={},
                                                           completeness={},config=config,access={},scheduled_target_guard=True,
                                                           now_et=c.datetime(2026,11,24,7,5,tzinfo=c.ET))
                self.assertEqual((fetch.call_count,debit.call_count),(1,1))
                if existing == 'swapped_after_open':
                    archived = target.with_suffix('.original')
                    self.assertEqual(archived.lstat().st_ino,inode)
                    self.assertEqual(archived.read_bytes(),raw)
                    self.assertEqual(target.read_bytes(),b'!' + raw[1:])
                else:
                    self.assertEqual(target.lstat().st_ino,inode)
                    self.assertEqual(target.read_bytes(),before)
                rows=c.read_daily_series(data,provider=c.TWELVE_PROVIDER,symbol='ABC')
                if existing == 'identical':
                    self.assertEqual(result['status'],'ok')
                    self.assertEqual(rows,[old,new])
                else:
                    self.assertEqual(result['status'],'partial')
                    self.assertEqual(rows,[old])
                diagnostic=json.loads((data/result['result_state_path']).read_bytes())
                self.assertNotIn('retained_price_packet_candidates',diagnostic)

    def test_linked_packet_parent_cannot_create_outside_directory(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            store = root / 'store'; store.mkdir()
            outside = root / 'outside'; outside.mkdir()
            (store / 'collector-state').symlink_to(outside, target_is_directory=True)
            target = store / 'collector-state' / '2026-11' / 'packet.json'
            with self.assertRaises((OSError, c.MarketDataConflict)):
                c._retain_daily_response_packet(store, target, b'packet')
            self.assertFalse((outside / '2026-11').exists())

    def test_scheduled_source_missing_volume_is_row_local(self):
        with tempfile.TemporaryDirectory() as work:
            data = Path(work) / 'data/market-data'
            data.mkdir(parents=True)
            def row(day, **fields):
                return dict(datetime=day, open='10', high='12', low='9', close='11', **fields)
            old = dict(trade_date='2026-11-18', open=10., high=12., low=9., close=11., volume=30.)
            c.append_daily_bars(data, provider=c.TWELVE_PROVIDER, symbol='ABC', asset_class='stocks',
                bars=[old], series_semantics='daily_regular_ohlcv', adjustment_semantics='provider_reported')
            config = {'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
                'twelve_data_daily':{'history_outputsize':64,'bootstrap_minimum_records':1,
                    'overlap_revision_policy':'price_only_volume_blocked_v1'}}}
            access={'twelve_data_basic':{'interval_daily':'1day','base_url':'https://fixture.invalid',
                'time_series_path':'/time_series'},'http':{'timeout_seconds':1,'user_agent':'fixture'}}
            def collect(day, values):
                with (patch.dict(os.environ,{'TWELVE_DATA_API_KEY':'fixture'}),
                      patch.object(c, '_http_json', return_value={'values':values}) as provider,
                      patch.object(c, 'wait_for_twelve_budget'), patch.object(c,'consume_twelve_credit') as debit,
                      patch.object(c,'_daily_universe',return_value=[('ABC','stocks')]),
                      patch.object(c,'_load_daily_basis_owner',return_value={})):
                    result=c.collect_previous_session_eod(trade_date=day,store_root=data,watchlist={},
                        completeness={},config=config,access=access,scheduled_target_guard=True,
                        now_et=c.datetime.fromisoformat(day+'T07:05:00-05:00'))
                    return result['status'],provider.call_count,debit.call_count
            self.assertEqual(collect('2026-11-24',[row('2026-11-18'),row('2026-11-19',volume='0'),
                row('2026-11-20',volume='77'),row('2026-11-23',volume='')]),('ok',1,1))
            read=lambda: c.read_affine_ordinary_daily_series(data,provider=c.TWELVE_PROVIDER,
                symbol='ABC',asset_class='stocks',identity_effective_from=None)
            rows, segments=read()
            self.assertEqual(rows[0],old)
            self.assertEqual([x.get('volume') for x in rows],[30,0,77,None])
            self.assertFalse(any(x.get('volume_policy')=='BLOCKED_UNRESOLVED' for x in segments))
            self.assertEqual([(x['start'],x['end']) for x in segments if x.get('volume_policy')=='SOURCE_VOLUME_ABSENT_ROW'],[(3,3)])
            self.assertEqual(collect('2026-11-24',[]),('ok',0,0))
            self.assertEqual(collect('2026-11-25',[row('2026-11-23',volume='123'),row('2026-11-24',volume='222')]),('ok',1,1))
            self.assertEqual([x.get('volume') for x in read()[0]],[30,0,77,None,222])
            with patch.object(c,'_http_json', return_value={'values':[row('2026-11-23')]}):
                self.assertEqual(c.fetch_twelve_daily('ABC','fixture',access,outputsize=1)[0]['volume'],0.0)

    def _scheduled_actual_wire(self, data, values):
        config = {'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
            'twelve_data_daily':{'history_outputsize':64,'bootstrap_minimum_records':1,
                'overlap_revision_policy':'price_only_volume_blocked_v1'}}}
        access={'twelve_data_basic':{'interval_daily':'1day','base_url':'https://fixture.invalid',
            'time_series_path':'/time_series'},'http':{'timeout_seconds':1,'user_agent':'fixture'}}
        with (patch.dict(os.environ,{'TWELVE_DATA_API_KEY':'fixture'}),
              patch.object(c, '_http_json', return_value={'values':values}) as provider,
              patch.object(c, 'wait_for_twelve_budget'), patch.object(c,'consume_twelve_credit') as debit,
              patch.object(c,'_daily_universe',return_value=[('ABC','stocks')]),
              patch.object(c,'_load_daily_basis_owner',return_value={})):
            result=c.collect_previous_session_eod(trade_date='2026-11-24',store_root=data,
                watchlist={},completeness={},config=config,access=access,scheduled_target_guard=True,
                now_et=c.datetime.fromisoformat('2026-11-24T07:05:00-05:00'))
            self.assertEqual((provider.call_count,debit.call_count),(1,1))
            return result

    def test_scheduled_existing_quarantine_can_compare_absent_volume(self):
        with tempfile.TemporaryDirectory() as work:
            data=Path(work)
            old=dict(trade_date='2026-11-20',open=10.,high=12.,low=9.,close=11.)
            c.append_daily_bars(data,provider=c.TWELVE_PROVIDER,symbol='ABC',asset_class='stocks',
                bars=[old],series_semantics='daily_regular_ohlcv',lineage={'volume_policy':'BLOCKED_UNRESOLVED'})
            result=self._scheduled_actual_wire(data,[
                dict(datetime='2026-11-20',open='10',high='12',low='9',close='11'),
                dict(datetime='2026-11-23',open='10',high='12',low='9',close='11',volume='77')])
            self.assertEqual(result['status'],'ok')
            rows, segments=c.read_affine_ordinary_daily_series(data,provider=c.TWELVE_PROVIDER,
                symbol='ABC',asset_class='stocks',identity_effective_from=None)
            self.assertEqual(rows,[old,dict(old,trade_date='2026-11-23')])
            self.assertEqual([s['volume_policy'] for s in segments],['BLOCKED_UNRESOLVED']*2)

    def test_scheduled_does_not_publish_coerced_invalid_wire(self):
        for invalid in ({'volume':True},{'volume':'42.00000000000000001'},
                        {'volume':'9007199254740993'},{'open':True}):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as work:
                data=Path(work)
                row=dict(datetime='2026-11-23',open='10',high='12',low='1',close='11',volume='42')
                row.update(invalid)
                result=self._scheduled_actual_wire(data,[row])
                self.assertEqual(result['status'],'partial')
                self.assertFalse(c._series_index_path(data,c.TWELVE_PROVIDER,'ABC').exists())

    def test_numeric_volume_precision_survives_wire_decode_for_validation(self):
        from io import BytesIO
        class Response(BytesIO):
            status=200
            headers={'content-type':'application/json'}
        raw=b'{"values":[{"datetime":"2026-11-23","open":10,"high":12,"low":9,"close":11,"volume":42.00000000000000001}]}'
        access={'twelve_data_basic':{'interval_daily':'1day','base_url':'https://fixture.invalid',
            'time_series_path':'/time_series'},'http':{'timeout_seconds':1,'user_agent':'fixture'}}
        with patch.object(c.urllib.request,'urlopen',return_value=Response(raw)):
            data=c.fetch_twelve_daily('ABC','fixture',access,outputsize=1,strict_scheduled_wire=True)
        self.assertEqual(data.invalid_numeric_dates,{'2026-11-23'})

    def test_scheduled_keeps_invalid_raw_rows_for_ambiguity_checks(self):
        valid=dict(datetime='2026-11-23',open='10',high='12',low='9',close='11')
        invalid_target=dict(valid,volume='not-numeric',close='10.75')
        invalid_overlap=dict(invalid_target,datetime='2026-11-20')
        for extra in (invalid_target,invalid_overlap,dict(valid,volume='77')):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as work:
                data=Path(work)
                old=dict(trade_date='2026-11-20',open=10.,high=12.,low=9.,close=11.,volume=31.)
                c.append_daily_bars(data,provider=c.TWELVE_PROVIDER,symbol='ABC',asset_class='stocks',
                    bars=[old],series_semantics='daily_regular_ohlcv')
                result=self._scheduled_actual_wire(data,[valid,extra])
                self.assertEqual(result['status'],'partial')
                self.assertEqual(c.read_daily_series(data,provider=c.TWELVE_PROVIDER,symbol='ABC'),[old])

    def test_scheduled_quota_observation_is_private_exact_and_never_refetches(self):
        from datetime import datetime, timedelta
        from email.message import Message
        from email.utils import format_datetime
        from io import BytesIO
        default_anchor = datetime.fromisoformat('2026-11-24T12:05:20+00:00')
        raw = b'{"values":[{"datetime":"2026-11-23","open":"10","high":"12","low":"9","close":"11","volume":"100"}]}'
        config={'collector':{'budgets':{'twelve_data_basic':{'hard_credits_per_day':200,'hard_credits_per_minute':8}},
            'twelve_data_daily':{'history_outputsize':64,'bootstrap_minimum_records':1,
                'overlap_revision_policy':'price_only_volume_blocked_v1'}}}
        access={'twelve_data_basic':{'base_url':'https://api.twelvedata.com','time_series_path':'/time_series',
                'interval_daily':'1day'},'http':{'timeout_seconds':10,'user_agent':'fixture'}}
        for variant in ('exact','duplicate','missing','redirect','stale','cached','malformed','cross_minute',
                        'body_spoof','origin_previous_minute','origin_next_minute'):
            anchor = default_anchor.replace(second={'origin_previous_minute':2,'origin_next_minute':57}.get(variant,20))
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as work:
                scratch=Path(work)
                root=scratch/'data/market-data'
                root.mkdir(parents=True)
                if variant=='exact':
                    subprocess.run(['git','init','-q',scratch],check=True)
                def opens(request, **_):
                    wire=(raw[:-1]+b',"provider_quota_observation":{"left":99}}' if variant=='body_spoof' else raw)
                    response=BytesIO(wire)
                    response.status=200
                    response.geturl=lambda:request.full_url
                    response.headers=Message()
                    response.headers.add_header('content-type','application/json')
                    provider_offset={'stale':-300,'origin_previous_minute':-3,'origin_next_minute':4}.get(variant,0)
                    response.headers.add_header('date',format_datetime(anchor+timedelta(seconds=provider_offset),usegmt=True))
                    response.headers.add_header('api-credits-used','1')
                    if variant not in ('missing','body_spoof'):
                        response.headers.add_header('api-credits-left','7, 9' if variant=='malformed' else '7')
                    if variant=='duplicate':
                        response.headers.add_header('api-credits-left','7')
                    if variant=='cached': response.headers.add_header('age','15')
                    return response
                def opener(redirect):
                    redirect.seen=variant=='redirect'
                    return type('Opener',(),{'open':staticmethod(opens)})()
                with (patch.dict(os.environ,{'TWELVE_DATA_API_KEY':'fixture-never-persist','MARKET_DATA_STORE_INPUT_SHA':'1'*40,
                        'MARKET_DATA_COMPUTE_SHA':'2'*40,'GITHUB_RUN_ID':'999','GITHUB_RUN_ATTEMPT':'1'}),
                      patch.object(c,'_daily_universe',return_value=[('ABC','stocks')]),
                      patch.object(c,'_load_daily_basis_owner',return_value={}),
                      patch.object(c,'wait_for_twelve_budget'),patch.object(c,'consume_twelve_credit') as debit,
                      patch.object(c.urllib.request,'build_opener',side_effect=opener) as transport,
                      patch.object(c.urllib.request,'urlopen',side_effect=opens) as old_transport,
                      patch.object(c,'_quota_utc_now',side_effect=(anchor,anchor+timedelta(seconds=(41 if variant=='cross_minute' else 1))),create=True)):
                    result=c.collect_previous_session_eod(trade_date='2026-11-24',store_root=root,watchlist={},
                        completeness={},config=config,access=access,scheduled_target_guard=True,now_et=anchor)
                self.assertEqual(result['status'],'ok')
                self.assertEqual(transport.call_count+old_transport.call_count,1)
                self.assertEqual(debit.call_count,1)
                diag_raw=(root/result['result_state_path']).read_bytes()
                self.assertNotIn(b'fixture-never-persist',diag_raw)
                self.assertNotIn(b'api.twelvedata.com',diag_raw)
                self.assertNotIn('provider_quota_observation',result)
                observed=json.loads(diag_raw)['provider_quota_observation']
                if variant=='exact':
                    self.assertEqual(observed,dict(status='observed_not_entitlement',provider='twelve_data_basic',
                        used=1,left=7,accounting_et_date='2026-11-24',utc_minute='2026-11-24T12:05Z',
                        request_started_at_utc=anchor.isoformat(),
                        response_observed_at_utc=(anchor+timedelta(seconds=1)).isoformat()))
                    result_file=scratch/'fixture-result'
                    result_file.write_text(json.dumps(result))
                    published=build_manifest(store_root=root,result_file=result_file,request_id='quota-fixture',
                        trade_date='2026-11-24',stage='previous_session_eod')
                    refs=json.loads(published.read_bytes())['required_outputs']
                    diagnostic_hash=c.git_blob_sha_bytes(diag_raw)
                    self.assertIn(dict(path=result['result_state_path'],blob_sha=diagnostic_hash),refs)
                else:
                    self.assertEqual(observed,{'status':'unknown'})
