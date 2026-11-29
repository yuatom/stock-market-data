import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from scripts import market_data_store as data
from scripts import retained_price_only_slots as git
from scripts.verify_store_publication import verify_publication


class PrivateEodhdFallback(TestCase):
    def test_exact_store_gaps_only_and_persistent_reserved_attempt(self):
        from scripts import private_eodhd_fallback_intake as F
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo, remote, private = (root / k for k in ('checkout','remote','private'))
            for p in (repo,remote,private):
                p.mkdir(mode=0o700)
            git.val(remote,'init','-q','--bare','-b','main')
            git.val(repo,'init','-qb','main')
            git.val(repo,'remote','add','origin',str(remote))
            target='2026-11-27'
            old=dict(trade_date='2026-11-25',open=10,high=12,low=9,close=11,volume=5)
            identities={'READY':('etf',None),'FIRST':('etf',None),'SECOND':('stocks',None),'UNKNOWN':('etf',None)}
            for symbol, bar in [('READY',old|{'trade_date':target}),('FIRST',old),('SECOND',old)]:
                data.append_daily_bars(repo/'data/market-data',provider='twelve_data_basic',
                    symbol=symbol, asset_class=identities[symbol][0], series_semantics='daily_regular_ohlcv',
                    bars=[bar])
            git.val(repo,'add','data'); git.val(repo,'commit','-qm','primary input')
            previous=git.val(repo,'rev-parse','HEAD')
            accounting='2026-11-30'
            compute='5'*40
            run_id='456'
            token=hashlib.sha256((run_id+'-1').encode()).hexdigest()[:16]
            d=f'collector-state/2026-11/{accounting}-previous_session_eod-{token}-conflicts.json'
            payload=dict(schema_version=1,trade_date=accounting,
                diagnostic_authority='non_authoritative_conflict_evidence',
                compute_sha=compute,store_input_sha=previous,
                ordinary_target_progress={'target_eod_session':target,'accounting_et_date':accounting},
                invocation={'mode':'previous_session_eod','event':'schedule','run_id':run_id,'run_attempt':'1',
                    'repository':'yuatom/stock-market-data','workflow':'Market Data Collector',
                    'invocation_id':run_id+'-1'})
            d_file=repo/'data/market-data'/d
            d_file.parent.mkdir(parents=True)
            d_file.write_bytes(git.encode(payload))
            req='scheduled-'+accounting+'-previous_session_eod'
            request_token=hashlib.sha256(req.encode()).hexdigest()[:16]
            manifest=d_file.parent/f'{accounting}-previous_session_eod-{request_token}-publication.json'
            manifest.write_bytes(git.encode(dict(schema_version=1,request_id=req,
                trade_date=accounting,stage='previous_session_eod',
                required_outputs=[dict(path=d,blob_sha=git.blob(d_file.read_bytes()))])))
            git.val(repo,'add','data'); git.val(repo,'commit','-qm','synthetic primary snapshot')
            sha=git.val(repo,'rev-parse','HEAD')
            git.val(repo,'push','-q','origin','main',sha+':'+git.TAG+sha)
            wire=b'[{"date":"2026-11-27","open":10,"high":12,"low":9,"close":11,"adjusted_close":8}]'
            fetch=Mock(side_effect=(TimeoutError('never retry'),wire))
            load=Mock(return_value='synthetic-key')
            now=datetime(2026,11,30,12,7,tzinfo=timezone.utc)
            proof=verify_publication(repo,sha,required_manifest=manifest.relative_to(repo).as_posix())
            kwargs=dict(store=repo,primary_commit=sha,universe=identities,
                approved_provider_symbols={s:s+'.US' for s in identities},local_state=private,
                included_units_remaining=2,load_credential=load,fetch=fetch,publication=proof,run_id=run_id,compute_commit=compute,clock=lambda:now)
            self.assertEqual(F.collect_candidates(**(kwargs|{'run_id':'457'}))['outcomes'],{})
            self.assertEqual(F.collect_candidates(**(kwargs|{'publication':None}))['outcomes'],{})
            self.assertEqual(load.call_count,0)
            self.assertEqual(fetch.call_count,0)
            late_dir=root/'late'
            late_dir.mkdir(mode=0o700)
            late=datetime(2026,11,30,14,31,tzinfo=timezone.utc)
            live_time=[now]
            def slow_loader():
                live_time[0]=late
                return 'synthetic-key'
            self.assertEqual(F.collect_candidates(**(kwargs|{'local_state':late_dir,
                'clock':lambda:live_time[0],'load_credential':slow_loader}))['outcomes'],
                {'FIRST':'outside_current_window'})
            self.assertEqual(fetch.call_count,0)
            self.assertFalse((late_dir/'eodhd-attempts.sqlite3').exists())
            locked=root/'locked'
            locked.mkdir(mode=0o700)
            self.assertEqual(F.collect_candidates(**(kwargs|{'local_state':locked,
                'load_credential':Mock(side_effect=OSError('locked synthetic keychain'))}))['outcomes'],
                {'FIRST':'credential_unavailable'})
            self.assertFalse((locked/'eodhd-attempts.sqlite3').exists())
            result=F.collect_candidates(**kwargs)
            self.assertEqual(result['outcomes'],{'FIRST':'unavailable','SECOND':'candidate'})
            self.assertEqual(result['candidates']['SECOND']['ohlc']['close'],'11')
            self.assertFalse(result['candidates']['SECOND']['market_fact_authority'])
            retained_dir=private/'eodhd-candidates'
            self.assertEqual(retained_dir.stat().st_mode & 0o777,0o700)
            retained=retained_dir/'2026-11-27-SECOND.json'
            self.assertEqual(retained.read_bytes(),wire)
            self.assertEqual(retained.stat().st_mode & 0o777,0o600)
            self.assertFalse((retained_dir/'2026-11-27-FIRST.json').exists())
            self.assertEqual(fetch.call_args_list[0].args,('FIRST.US',target,'synthetic-key'))
            self.assertEqual(fetch.call_args_list[1].args,('SECOND.US',target,'synthetic-key'))
            self.assertEqual(load.call_count,1)
            replay=F.collect_candidates(**(kwargs|{'included_units_remaining':0}))
            self.assertEqual(replay['outcomes'],{'FIRST':'already_attempted','SECOND':'retained_candidate'})
            self.assertEqual(replay['candidates']['SECOND'],result['candidates']['SECOND'])
            self.assertEqual(fetch.call_count,2)
            self.assertEqual(load.call_count,1)
            self.assertEqual(git.val(remote,'rev-parse','main'),sha)
            self.assertEqual(git.val(repo,'status','--porcelain'),'')
            held=root/'held'
            held.mkdir(mode=0o700)
            one=Mock(side_effect=F.PrivateEodhdTransportError(stop_primary=True))
            self.assertEqual(F.collect_candidates(**(kwargs|{'local_state':held,'fetch':one})),
                {'outcomes':{'FIRST':'provider_held'},'candidates':{}})
            one.assert_called_once()
            self.assertEqual(F.reserve_attempt(held,'2026-11-30',target,'FIRST',4),'already_attempted')
            from scripts.hosted_eodhd_attempt_ledger import HostedLedger
            host1=root/'host1';host1.mkdir(mode=0o700)
            host2=root/'host2';host2.mkdir(mode=0o700)
            uncertain=Mock(side_effect=TimeoutError('first worker lost its reply'))
            policy=dict(included_units_remaining=1,load_credential=Mock(return_value='synthetic-key'),
                        fetch=uncertain,attempt_backend=HostedLedger(repo,before_push=lambda:True))
            launch=F.collect_candidates(**(kwargs|policy|{'local_state':host1}))
            self.assertEqual(launch['outcomes'],{'FIRST':'unavailable','SECOND':'included_budget_unavailable'})
            uncertain.assert_called_once()
            second=root/'fresh-runner'
            git.val(root,'clone','-q','--no-hardlinks',str(remote),str(second))
            read_only=Mock(side_effect=AssertionError('replay must not load credentials'))
            check=F.collect_candidates(**(kwargs|policy|{'local_state':host2,'store':second,
                'load_credential':read_only,'attempt_backend':HostedLedger(second,before_push=lambda:True)}))
            self.assertEqual(check['outcomes'],{'FIRST':'already_attempted','SECOND':'included_budget_unavailable'})
            uncertain.assert_called_once()
            read_only.assert_not_called()
            (repo/'data/market-data/unrelated').write_text('new unrelated output')
            git.val(repo,'add','data'); git.val(repo,'commit','-qm','later nonordinary publication')
            newer=git.val(repo,'rev-parse','HEAD')
            git.val(repo,'push','-q','origin','main',newer+':'+git.TAG+newer)
            stale=verify_publication(repo,newer,required_manifest=manifest.relative_to(repo).as_posix())
            self.assertEqual(F.collect_candidates(**(kwargs|{'primary_commit':newer,'publication':stale})),
                {'outcomes':{},'candidates':{}})
            self.assertEqual(fetch.call_count,2)
            self.assertEqual(os.stat(private/'eodhd-attempts.sqlite3').st_mode & 0o777,0o600)

    def test_quota_never_claims_more_than_four_units_per_utc_day(self):
        from scripts import private_eodhd_fallback_intake as F
        with TemporaryDirectory() as root:
            state=Path(root).resolve()
            first='2026-11-30'
            target='2026-11-27'
            for i in range(4):
                self.assertEqual(F.reserve_attempt(state,first,target,'ETF'+str(i),20),'reserved')
            self.assertEqual(F.reserve_attempt(state,first,target,'NEW',20),'included_budget_unavailable')
            self.assertEqual(F.reserve_attempt(state,'2026-12-01',target,'ETF0',20),'already_attempted')
            self.assertEqual(F.reserve_attempt(state,'2026-12-01',target,'NEW',0),'included_budget_unavailable')
            self.assertEqual(F.reserve_attempt(state,'2026-12-01',target,'NEW',20),'reserved')

    def test_transport_is_one_pinned_dated_request_and_errors_never_echo_url(self):
        from urllib.parse import parse_qs, urlsplit
        from scripts import private_eodhd_fallback_intake as F
        wire=b'[{"date":"2026-11-27","open":1,"high":2,"low":1,"close":2}]'
        secret='test-secret-42'
        response=Mock(status=200)
        response.getheaders.return_value=[('Content-Type','application/json')]
        response.read.return_value=wire
        conn=Mock()
        conn.getresponse.return_value=response
        factory=Mock(return_value=conn)
        self.assertEqual(F.request_daily('SPY.US','2026-11-27',secret,connect=factory),wire)
        factory.assert_called_once()
        self.assertEqual(factory.call_args.args,('eodhd.com',))
        self.assertEqual(conn.request.call_count,1)
        method,path=conn.request.call_args.args[:2]
        self.assertEqual((method,urlsplit(path).path),('GET','/api/eod/SPY.US'))
        self.assertEqual(parse_qs(urlsplit(path).query),{
            'api_token':[secret],'from':['2026-11-27'],'to':['2026-11-27'],'period':['d'],'fmt':['json']})
        conn.close.assert_called_once()
        for status in (302,401,402,403,404,429,500):
            with self.subTest(status=status):
                conn.reset_mock()
                response.status=status
                response.getheaders.return_value=[('Location','https://bad.invalid/?secret='+secret)]
                with self.assertRaises(F.PrivateEodhdTransportError) as e:
                    F.request_daily('SPY.US','2026-11-27',secret,connect=factory)
                self.assertNotIn(secret,str(e.exception))
                self.assertIs(e.exception.stop_primary,status in {401,402,403,429})
                conn.request.assert_called_once()
                conn.close.assert_called_once()
                response.read.assert_not_called()
        conn.request.side_effect=TimeoutError('failed path has '+secret)
        with self.assertRaises(F.PrivateEodhdTransportError) as e:
            F.request_daily('SPY.US','2026-11-27',secret,connect=factory)
        self.assertNotIn(secret,str(e.exception))
        self.assertIsNone(e.exception.__cause__)
