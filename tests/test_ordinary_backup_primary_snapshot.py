import unittest
from unittest.mock import Mock
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import market_data_store as store
from scripts import retained_price_only_dispatch as dispatch
from scripts import retained_price_only_slots as slots


class OrdinaryBackupPrimarySnapshot(unittest.TestCase):
    def test_complete_affine_series_distinguishes_existing_from_real_gap(self):
        with TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            repo=root/'repo';repo.mkdir()
            slots.val(repo,'init','-qb','main')
            base_path=repo/'data/market-data'
            first=dict(trade_date='2026-11-25',open=10,high=12,low=9,close=11,volume=5)
            def append(row):
                store.append_daily_bars(base_path,provider='twelve_data_basic',symbol='SPY',
                    asset_class='etf',series_semantics='daily_regular_ohlcv',bars=[row])
                slots.val(repo,'add','--','data/market-data')
                slots.val(repo,'commit','-qm','fixture')
                return slots.val(repo,'rev-parse','HEAD')
            slots.val(repo,'commit','-qm','empty','--allow-empty')
            empty=slots.val(repo,'rev-parse','HEAD')
            prior=append(first)
            present=append(first|{'trade_date':'2026-11-27'})
            earlier_state=dispatch.ordinary_spy_snapshot_state(repo,prior,'2026-11-27')
            self.assertEqual(earlier_state,'verified_exact_target_gap')
            self.assertEqual(dispatch.ordinary_spy_snapshot_state(repo,present,'2026-11-27'),'native_already_qualified')
            package=Mock(side_effect=AssertionError('primary filled; fallback must not run'))
            self.assertIsNone(dispatch.plan_spy_after_primary(repo,present,'2026-11-27',
                load_approved_package=package,request_id='301-1'))
            package.assert_not_called()
            self.assertEqual(dispatch.ordinary_spy_snapshot_state(repo,empty,'2026-11-27'),'unverified')
            with self.assertRaises(dispatch.ClosedHold):
                dispatch.plan_spy_after_primary(repo,empty,'2026-11-27',
                    load_approved_package=package,request_id='301-1')
            package.assert_not_called()
            shard=next(base_path.rglob('000000.json'))
            shard.write_text('{}')
            self.assertEqual(dispatch.ordinary_spy_snapshot_state(repo,present,'2026-11-27'),'native_already_qualified')
            slots.val(repo,'add','--','data/market-data');slots.val(repo,'commit','-qm','corrupt fixture')
            self.assertEqual(dispatch.ordinary_spy_snapshot_state(repo,slots.val(repo,'rev-parse','HEAD'),
                '2026-11-27'),'unverified')

    def test_final_store_gap_selector_is_ordinary_universe_not_spy_only(self):
        with TemporaryDirectory() as directory:
            repo=Path(directory).resolve()
            slots.val(repo,'init','-qb','main')
            root=repo/'data/market-data'
            target='2026-11-27'
            earlier=dict(trade_date='2026-11-25',open=10,high=12,low=9,close=11,volume=5)
            for symbol,asset,bar in (
                    ('SPY','etf',earlier|{'trade_date':target}),
                    ('TME','stocks',earlier),('UUP','etf',earlier)):
                store.append_daily_bars(root,provider='twelve_data_basic',symbol=symbol,
                    asset_class=asset,series_semantics='daily_regular_ohlcv',bars=[bar])
            slots.val(repo,'add','--','data/market-data');slots.val(repo,'commit','-qm','fixture')
            commit=slots.val(repo,'rev-parse','HEAD')
            candidate={'SPY':('etf',None),'TME':('stocks',None),'UUP':('stocks',None),
                       'UNKNOWN':('etf',None),'BAD/../NAME':('etf',None)}
            actual=dispatch.ordinary_final_gap_states(repo,commit,target,universe=candidate)
            self.assertEqual(actual,{'SPY':'native_already_qualified','TME':'verified_exact_target_gap',
                                    'UUP':'unverified','UNKNOWN':'unverified','BAD/../NAME':'unverified'})
            store.append_daily_bars(root,provider='twelve_data_basic',symbol='TME',asset_class='stocks',
                series_semantics='daily_regular_ohlcv',bars=[earlier|{'trade_date':target}])
            self.assertEqual(dispatch.ordinary_final_gap_states(repo,commit,target,
                universe={'TME':('stocks',None)})['TME'],'verified_exact_target_gap')
            slots.val(repo,'add','--','data/market-data');slots.val(repo,'commit','-qm','primary completed')
            final=slots.val(repo,'rev-parse','HEAD')
            self.assertEqual(dispatch.ordinary_final_gap_states(repo,final,target,
                universe={'TME':('stocks',None)})['TME'],'native_already_qualified')

    def test_post_primary_plan_rechecks_publication_before_loading_the_sample(self):
        with TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            repo=root/'repo';repo.mkdir()
            remote=root/'store';remote.mkdir()
            slots.val(remote,'init','-q','--bare','-b','main')
            slots.val(repo,'init','-qb','main')
            slots.val(repo,'remote','add','origin',str(remote))
            base_path=repo/'data/market-data'
            day='2026-11-27'
            first=dict(trade_date='2026-11-25',open=10,high=12,low=9,close=11,volume=5)
            def primary(row):
                store.append_daily_bars(base_path,provider='twelve_data_basic',symbol='SPY',
                    asset_class='etf',series_semantics='daily_regular_ohlcv',bars=[row])
                slots.val(repo,'add','--','data/market-data')
                slots.val(repo,'commit','-qm','fixture')
                commit=slots.val(repo,'rev-parse','HEAD')
                slots.val(repo,'push','-q','origin','main',commit+':'+slots.TAG+commit)
                return commit
            base=primary(first)
            row=dict(mic='ARCX',symbol='SPY',asset_class='etf',currency='USD',session='regular',
                basis=slots.AS_TRADED,trade_date=day,schema_version=2,scheduled_close_et='13:00',
                close_decimal='11.22',kind='admitted_regular_daily_price_backup',
                purpose='prior_session_close_only',native_provider_receipt=False,
                admitted_at='2026-11-29T10:00:00Z')
            path=slots.evidence_path(row,'eodhd_eod')
            data=slots.encode(slots.key(row)|dict(schema_version=2,scheduled_close_et='13:00',
                close_decimal='11.22',kind='licensed_regular_daily_price_observation',
                source_id='eodhd_eod',url='https://eodhd.com',source_basis=slots.AS_TRADED_SOURCE_BASIS,
                observed_at='2026-11-29T09:50:00Z'))
            row['evidence']=[dict(source_id='eodhd_eod',path=path,blob_sha=slots.blob(data),sha256=slots.sha(data))]
            approved=Mock(return_value=(row,{path:data}))
            candidate=dispatch.plan_spy_after_primary(repo,base,day,load_approved_package=approved,request_id='301-1')
            approved.assert_called_once_with()
            self.assertEqual(len(candidate.additions),3)
            self.assertEqual(slots.val(remote,'rev-parse','main'),base)
            present=primary(first|{'trade_date':day})
            approved.reset_mock()
            with self.assertRaises(dispatch.ClosedHold):
                dispatch.plan_spy_after_primary(repo,base,day,load_approved_package=approved,request_id='301-1')
            self.assertIsNone(dispatch.plan_spy_after_primary(repo,present,day,load_approved_package=approved,request_id='301-1'))
            approved.assert_not_called()
