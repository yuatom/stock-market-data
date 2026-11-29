"""Fallback through the real collector must not relabel a mismatched response."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import market_data_collection as collector
import market_data_collectors as base

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-10-13"


class RegularBackupIdentityTest(unittest.TestCase):
    def test_conflicting_wire_identity_preserves_sparse_primary_and_peer(self):
        for wrong in ({"symbol": "BBB"}, {"interval": "5min"}, []):
            with self.subTest(wrong=wrong):
                self.check_collection(wrong, selected=collector.NASDAQ, status="partial")

    def test_matching_or_legacy_omitted_metadata_still_allows_real_fallback(self):
        for good in ({"symbol": "AAA", "interval": "1min"}, ..., None):
            with self.subTest(good=good):
                self.check_collection(good, selected=collector.TWELVE, status="ok")

    def test_repeated_wire_identity_cannot_shadow_a_conflict(self):
        for prefix in (
            '{"meta":{"symbol":"BBB","symbol":"AAA","interval":"1min"}',
            '{"meta":{"symbol":"AAA","interval":"5min","interval":"1min"}',
            '{"meta":{"symbol":"BBB"},"meta":{"symbol":"AAA","interval":"1min"}',
        ):
            with self.subTest(prefix=prefix):
                self.check_collection(..., selected=collector.NASDAQ, status="partial", prefix=prefix)

    def check_collection(self, meta, *, selected, status, prefix=None):
        access = base.load_yaml(ROOT / "config/market-data-collector-access.yaml")
        config = base.load_yaml(ROOT / "config/market-data-store.yaml")

        def primary(symbol, *args):
            minutes = (30,) if symbol == "AAA" else (30, 31)
            rows = [
                {"symbol": symbol, "asset_class": "etf", "session": "regular",
                 "event_time": f"{DAY}T09:{minute}:00-04:00",
                 "source_timestamp": f"{DAY}T09:{minute}:00-04:00",
                 "last_sale": 100.0, "source_contract": "nasdaq_public_chart_last_sale_volume_v1"}
                for minute in minutes
            ]
            return rows, {"provider": collector.NASDAQ, "target_window_match_count": len(rows)}

        payload = {"values": [
            {"datetime": f"{DAY} 09:{minute}:00", "close": "90"}
            for minute in (30, 31)
        ]}
        if meta is not ...:
            payload["meta"] = meta
        if prefix:
            class Response:
                status = 200
                headers = {"content-type": "application/json"}

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return (prefix + ',"values":' + json.dumps(payload["values"]) + '}').encode()

            transport_patch = mock.patch.object(base.urllib.request, "urlopen", return_value=Response())
        else:
            transport_patch = mock.patch.object(base, "_http_json", return_value=payload)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            "os.environ", {"TWELVE_DATA_API_KEY": "synthetic-test"}
        ), mock.patch.object(collector, "fetch_nasdaq_regular", side_effect=primary), transport_patch as transport, mock.patch.object(
            base, "wait_for_twelve_budget"
        ), mock.patch.object(
            base, "consume_twelve_credit"
        ) as debit:
            result = collector.collect_regular_window(
                mode="open_15m", stage=None, trade_date=DAY, start_et="09:30", end_et="09:32",
                store_root=Path(tmp), universe_config={"daily_series": [], "context_proxies": {}},
                config=config, access=access, eligible_universe=[("AAA", "etf"), ("BBB", "etf")],
            )
        self.assertEqual(result["status"], status)
        self.assertEqual(result["provider_counts"], {collector.NASDAQ: 2} if selected == collector.NASDAQ
                         else {collector.NASDAQ: 1, collector.TWELVE: 1})
        self.assertEqual(transport.call_count, 1)
        request = transport.call_args.args[0]
        self.assertIn("symbol=AAA&", request.full_url if prefix else request)
        self.assertEqual(debit.call_count, 1)
        if status == "partial":
            self.assertIn("qualification_rejected", result["reason_classes"]["AAA"])
            self.assertNotIn("qualification_rejected", result["reason_classes"]["BBB"])
