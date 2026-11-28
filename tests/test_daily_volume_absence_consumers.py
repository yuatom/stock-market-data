"""Production-shaped offline consumers of a row with provider volume absent."""
import hashlib
import tempfile
import unittest
from pathlib import Path

import admit_market_data_baseline as baseline
import backfill_market_data_tail as tail
import collect_dynamic_candidates as dynamic


class DailyVolumeAbsenceConsumers(unittest.TestCase):
    def setUp(self):
        self.h = baseline.load_helpers()
        self.base = dict(trade_date='2026-11-24', open=10., high=12., low=9., close=11.)
        self.fetched = [dict(self.base, volume=123.), dict(self.base, trade_date='2026-11-25', volume=222.)]

    def seed(self, root):
        store = self.h.store
        packet = store.canonical_bytes(dict(kind='normalized_daily_price_only_evidence',
            symbol='ABC', execution_day='2026-11-25', records=[self.base],
            schema_version=1, volume_policy='BLOCKED_UNRESOLVED'))
        digest = hashlib.sha256(packet).hexdigest()
        path = f'collector-state/2026-11/price-only-{digest}.json'
        (root / path).parent.mkdir(parents=True)
        (root / path).write_bytes(packet)
        store.append_daily_bars(root, provider=self.h.collectors.TWELVE_PROVIDER, symbol='ABC',
            asset_class='stocks', bars=[self.base], series_semantics='daily_regular_ohlcv',
            lineage={'ingest_trade_date':'2026-11-25'}, source_missing_volume_lineage={
                'normalized_evidence_path':path, 'normalized_evidence_sha256':digest})
        return store.read_affine_ordinary_daily_series(root, provider=self.h.collectors.TWELVE_PROVIDER,
            symbol='ABC', asset_class='stocks', identity_effective_from=None)

    def test_tail_append_preserves_row_local_absence(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows, segments = self.seed(Path(tmp))
            item = dict(symbol='ABC', existing=rows, old_index=dict(lineage_segments=segments),
                effective=None, target_records=1, outputsize=3)
            tail.qualify_tail(self.h, item, self.fetched, '2026-11-25', price_only=True,
                read_prior_packet=lambda name:(Path(tmp)/name).read_bytes())
            self.assertEqual(item['volume_policy'], 'PRESERVED_PROVIDER_VOLUME')
            self.assertEqual(item['rows'], [self.base, self.fetched[1]])

    def test_dynamic_append_preserves_row_local_absence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.seed(root)
            dynamic._append_price_only_history(symbol='ABC', eligible=self.fetched,
                store_root=root, trade_date='2026-11-26', target_records=3,
                evidence_path='unused', evidence_digest='unused')
            self.assertEqual(self.h.store.read_daily_series(root,
                provider=self.h.collectors.TWELVE_PROVIDER, symbol='ABC'), [self.base, self.fetched[1]])

    def test_tail_still_rejects_absence_without_exact_row_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows, segments = self.seed(Path(tmp))
            for marker in ({}, {'start':0,'end':1,'volume_policy':'SOURCE_VOLUME_ABSENT_ROW'},
                           dict(segments[-1],start=True,end=True)):
                with self.subTest(marker=marker), self.assertRaises(tail.RecoveryError):
                    tail.qualify_tail(self.h, dict(symbol='ABC',existing=rows,
                        old_index=dict(lineage_segments=[marker]),effective=None,
                        target_records=1,outputsize=3), self.fetched, '2026-11-25', price_only=True)

    def test_price_and_present_volume_are_still_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows, segments = self.seed(Path(tmp))
            from scripts.eleven_symbol_append import compare_source_volume_overlap
            for modified in (dict(volume=-1), dict(volume=float('nan')), dict(volume=12.5),
                             dict(volume=True),dict(high=13.)):
                with self.subTest(modified=modified):
                    comparison = compare_source_volume_overlap(rows[0],
                        dict(self.fetched[0],**modified),old_absent=True)
                    self.assertFalse(comparison['price_eligible'])
            self.assertTrue(compare_source_volume_overlap(rows[0],self.fetched[0],
                old_absent=True)['price_eligible'])

    def test_dynamic_rejects_corruption_of_inherited_absence_packet(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows, segments = self.seed(root)
            packet = root / segments[-1]['normalized_evidence_path']
            original = packet.read_bytes()
            for corrupt in (b'{}', None):
                with self.subTest(corrupt=corrupt):
                    if corrupt is None:
                        packet.unlink()
                    else:
                        packet.write_bytes(corrupt)
                    with self.assertRaises(dynamic.store.MarketDataConflict):
                        dynamic._append_price_only_history(symbol='ABC', eligible=self.fetched,
                            store_root=root, trade_date='2026-11-26', target_records=3,
                            evidence_path='unused', evidence_digest='unused')
                    self.assertEqual(dynamic.store.read_daily_series(root,
                        provider=self.h.collectors.TWELVE_PROVIDER, symbol='ABC'), rows)
                    packet.write_bytes(original)

    def test_tail_consumes_exact_prior_git_packet_not_worktree(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            root = repo / tail.recovery.PREFIX
            root.mkdir(parents=True)
            rows, segments = self.seed(root)
            def git(repo,*args):
                return subprocess.check_output(['git','-C',str(repo),*args], text=True).rstrip('\n')
            git(repo,'init','-q')
            git(repo,'add','.')
            git(repo,'-c','user.name=Fixture','-c','user.email=fixture@invalid',
                '-c','commit.gpgSign=false','commit','-qm','local source evidence')
            pinned=git(repo,'rev-parse','HEAD')
            (root / segments[-1]['normalized_evidence_path']).write_bytes(b'{}')
            item = dict(symbol='ABC',existing=rows,old_index=dict(lineage_segments=segments),
                effective=None,target_records=1,outputsize=3)
            tail.qualify_tail(self.h,item,self.fetched,'2026-11-25',price_only=True,
                read_prior_packet=tail.prior_packet_reader(repo,pinned))
            self.assertEqual(item['rows'],[self.base,self.fetched[1]])

            packet = root / segments[-1]['normalized_evidence_path']
            raw = git(repo,'show',f"{pinned}:{tail.recovery.PREFIX}{segments[-1]['normalized_evidence_path']}").encode()
            packet.write_bytes(raw+b"\n")
            git(repo,'add','.')
            git(repo,'-c','user.name=Fixture','-c','user.email=fixture@invalid',
                '-c','commit.gpgSign=false','commit','-qm','corrupted evidence')
            corrupt_pin=git(repo,'rev-parse','HEAD')
            with self.assertRaises(tail.RecoveryError):
                tail.qualify_tail(self.h,item,self.fetched,'2026-11-25',price_only=True,
                    read_prior_packet=tail.prior_packet_reader(repo,corrupt_pin))
