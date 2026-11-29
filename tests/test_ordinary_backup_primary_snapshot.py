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
