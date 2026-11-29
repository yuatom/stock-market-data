"""SMD43-P1-01: both native regular providers must discard malformed OHLCV."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import market_data_collectors as base
import market_data_collection as regular

INVALID = ("NaN", "Infinity", "-Infinity", "1e309", float("nan"), float("inf"), float("-inf"))


class NonfiniteRegularProviderTest(unittest.TestCase):
    def test_number_rejects_nonfinite_inputs_and_accepts_finite(self):
        for value in INVALID:
            with self.subTest(value=str(value)):
                self.assertIsNone(regular._number(value))
        self.assertEqual(regular._number("1,000.25"), 1000.25)

    def test_nasdaq_real_parser_discards_invalid_last_sale_or_volume(self):
        timestamp = int(datetime.fromisoformat("2026-10-13T09:30:00-04:00").timestamp() * 1000)
        access = {
            "http": {"timeout_seconds": 10, "user_agent": "test"},
            "nasdaq_public_intraday": {
                "regular_session_endpoint_template": "https://example.invalid/{symbol}/{asset_class}",
                "chart_array": "data.chart",
                "timestamp_field": "x", "last_sale_price_field": "y",
                "reported_minute_volume_field": "w",
            },
        }
        for field in ("y", "w"):
            for value in INVALID:
                with self.subTest(field=field, value=str(value)):
                    rows = [
                        {"x": timestamp + 60000 * minute, "y": "101", "w": "10"}
                        for minute in (0, 1, 2)
                    ]
                    rows[1][field] = value
                    with mock.patch.object(
                        base, "_http_json", return_value={"data": {"chart": rows}}
                    ):
                        facts, _diag = regular.fetch_nasdaq_regular(
                            "KWEB", "etf", "2026-10-13", "09:30", "09:33", access
                        )
                    self.assertEqual(len(facts), 2)
                    self.assertTrue(all(regular._finite_regular_fact(f) for f in facts))
                    self.assertFalse(regular._full_window_from_one_provider(
                        facts, "2026-10-13", "09:30", "09:33"
                    ))

    def test_twelve_real_parser_discards_invalid_close_ohlc_or_volume(self):
        access = {
            "http": {"timeout_seconds": 10, "user_agent": "test"},
            "twelve_data_basic": {
                "base_url": "https://example.invalid", "time_series_path": "/time_series",
                "api_key_env": "TWELVE_DATA_API_KEY",
            },
        }
        config = {"collector": {"budgets": {"twelve_data_basic": {
            "hard_credits_per_day": 200, "hard_credits_per_minute": 8,
        }}}}
        for field in ("open", "high", "low", "close", "volume"):
            for value in INVALID:
                with self.subTest(field=field, value=str(value)):
                    rows = [
                        {
                            "datetime": f"2026-10-13 09:{minute:02d}:00",
                            "open": "101", "high": "102", "low": "100",
                            "close": "101", "volume": "10",
                        }
                        for minute in (30, 31, 32)
                    ]
                    rows[1][field] = value
                    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                        "os.environ", {"TWELVE_DATA_API_KEY": "unit-test"}
                    ), mock.patch.object(
                        base, "_http_json", return_value={"values": rows}
                    ), mock.patch.object(
                        base, "wait_for_twelve_budget"
                    ), mock.patch.object(base, "consume_twelve_credit"):
                        facts, _diag = regular.fetch_twelve_regular(
                            "KWEB", "etf", "2026-10-13", "09:30", "09:33",
                            store_root=Path(tmp), config=config, access=access,
                        )
                    self.assertEqual(len(facts), 2)
                    self.assertTrue(all(regular._finite_regular_fact(f) for f in facts))
                    self.assertFalse(regular._full_window_from_one_provider(
                        facts, "2026-10-13", "09:30", "09:33"
                    ))


    def test_regular_fetch_paths_distinguish_missing_zero_positive_and_invalid_volume(self):
        from datetime import timedelta
        start = datetime.fromisoformat("2026-10-13T09:30:00-04:00")
        absent = object()
        volumes = [absent, None, "", "N/A", "0", "7", "-1", "bad", "Infinity"]
        access = {
            "http": {"timeout_seconds": 10, "user_agent": "fixture"},
            "nasdaq_public_intraday": {"regular_session_endpoint_template": "https://fixture.invalid/{symbol}/{asset_class}"},
            "twelve_data_basic": {"base_url": "https://fixture.invalid", "time_series_path": "/time_series",
                                 "api_key_env": "TWELVE_DATA_API_KEY"},
        }
        config = {"collector": {"budgets": {"twelve_data_basic": {
            "hard_credits_per_day": 200, "hard_credits_per_minute": 8}}}}
        for provider in ("nasdaq", "twelve"):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as tmp:
                rows = []
                for i, raw in enumerate(volumes):
                    instant = start + timedelta(minutes=i)
                    if provider == "nasdaq":
                        row = {"x": int(instant.timestamp() * 1000), "y": "101"}
                        wire_volume, stored_volume = "w", "reported_volume"
                    else:
                        row = {"datetime": instant.strftime("%Y-%m-%d %H:%M:%S"),
                               "open": "101", "high": "102", "low": "100", "close": "101"}
                        wire_volume = stored_volume = "volume"
                    if raw is not absent:
                        row[wire_volume] = raw
                    rows.append(row)
                with (mock.patch.dict("os.environ", {"TWELVE_DATA_API_KEY": "fixture"}),
                      mock.patch.object(base, "_http_json", return_value={"data": {"chart": rows}, "values": rows}) as fetch,
                      mock.patch.object(base, "wait_for_twelve_budget"), mock.patch.object(base, "consume_twelve_credit") as debit):
                    opts = ("KWEB", "etf", "2026-10-13", "09:30", "09:39")
                    if provider == "nasdaq":
                        facts, diag = regular.fetch_nasdaq_regular(*opts, access)
                    else:
                        facts, diag = regular.fetch_twelve_regular(*opts, store_root=Path(tmp), config=config, access=access)
                    self.assertEqual(fetch.call_count, 1)
                    self.assertEqual(debit.call_count, int(provider == "twelve"))
                self.assertEqual(len(facts), 7)
                self.assertTrue(all(regular._finite_regular_fact(f) for f in facts))
                self.assertTrue(all(stored_volume not in f for f in facts[:4]))
                self.assertEqual([f[stored_volume] for f in facts[4:6]], [0.0, 7.0])
                self.assertNotIn(stored_volume, facts[6])
                self.assertEqual(diag["missing_volume_row_count"], 4)
                self.assertEqual(diag["invalid_volume_row_count"], 3)
                contract = regular.NASDAQ if provider == "nasdaq" else regular.TWELVE
                ref, blob = regular._write_regular_capture(
                    Path(tmp), "2026-10-13", "open_15m", "KWEB", contract,
                    facts, start.isoformat(), "09:30", "09:39")
                durable = json.loads((Path(tmp) / ref).read_bytes())
                self.assertEqual(durable["qualified_facts"], facts)
                self.assertTrue(all(stored_volume not in f for f in durable["qualified_facts"][:4]))
                self.assertNotIn(stored_volume, durable["qualified_facts"][6])
                self.assertRegex(blob, r"^[0-9a-f]{40}$")



    def test_regular_http_underflow_never_creates_vol_zero(self):
        from datetime import timedelta
        start = datetime.fromisoformat("2026-10-13T09:30:00-04:00")
        access = {"http": {"timeout_seconds": 10, "user_agent": "fixture"},
            "nasdaq_public_intraday":{"regular_session_endpoint_template":"https://fixture.invalid/{symbol}"},
            "twelve_data_basic":{"base_url":"https://fixture.invalid","time_series_path":"/time_series"}}
        config = {"collector":{"budgets":{"twelve_data_basic":{"hard_credits_per_day":200,"hard_credits_per_minute":8}}}}
        for provider in ("nasdaq","twelve"):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as tmp:
                rows = []
                for i, value in enumerate(('WIRE_POS', 'WIRE_NEG', '1e-999', '-1e-999', 'WIRE_ZERO')):
                    at = start + timedelta(minutes=i)
                    if provider == 'nasdaq':
                        row = dict(x=int(at.timestamp()*1000), y='101', w=value)
                    else:
                        row = dict(datetime=at.strftime('%Y-%m-%d %H:%M:%S'),open='101',high='102',
                                   low='100',close='101',volume=value)
                    rows.append(row)
                rows.append(dict(rows[0], **{('w' if provider=='nasdaq' else 'volume'):'WIRE_OVERFLOW'}))
                raw = json.dumps({"data":{"chart":rows},"values":rows}).replace('"WIRE_POS"', '1e-999').replace(
                    '"WIRE_NEG"', '-1e-999').replace('"WIRE_ZERO"', '0e-999').replace(
                    '"WIRE_OVERFLOW"', '1e999999999999999999999999999').encode()
                response = mock.MagicMock()
                response.__enter__.return_value = response
                response.status = 200
                response.headers = {"content-type":"application/json"}
                response.read.return_value = raw
                if provider == 'nasdaq':
                    with (mock.patch.object(base.urllib.request,'urlopen',return_value=response) as fetch,
                          mock.patch.object(regular,'fetch_twelve_regular',return_value=([],{})) as alternate):
                        result = regular.collect_regular_window(
                            mode='close_retry', stage='close', trade_date='2026-10-13',
                            start_et='09:30', end_et='09:35', store_root=Path(tmp),
                            universe_config={}, config=config, access=access,
                            eligible_universe=[('KWEB','etf')])
                        self.assertEqual(fetch.call_count, 1)
                        alternate.assert_not_called()
                    self.assertTrue(result['snapshot_written'])
                with (mock.patch.dict('os.environ', {'TWELVE_DATA_API_KEY':'fixture'}),
                      mock.patch.object(base.urllib.request,'urlopen',return_value=response) as fetch,
                      mock.patch.object(base,'wait_for_twelve_budget'),mock.patch.object(base,'consume_twelve_credit') as debit):
                    opts = ('KWEB','etf','2026-10-13','09:30','09:35')
                    if provider == 'nasdaq':
                        facts,diag=regular.fetch_nasdaq_regular(*opts,access)
                        field='reported_volume'
                    else:
                        facts,diag=regular.fetch_twelve_regular(*opts,store_root=Path(tmp),config=config,access=access)
                        field='volume'
                    self.assertEqual(fetch.call_count,1)
                    self.assertEqual(debit.call_count,int(provider=='twelve'))
                self.assertEqual(len(facts),5)
                self.assertTrue(all(field not in row for row in facts[:4]))
                self.assertEqual(facts[4][field],0.0)
                self.assertEqual(diag['invalid_volume_row_count'],5)


    def test_shared_strict_daily_wire_flags_only_invalid_dates(self):
        from io import BytesIO
        class Response(BytesIO):
            status=200
            headers={"content-type":"application/json"}
        raw = (b'{"values":[{"datetime":"2026-11-20","open":10,"high":12,"low":9,"close":11,'
               b'"volume":1e999999999999999999999999999},{"datetime":"2026-11-23",'
               b'"open":10,"high":12,"low":9,"close":11,"volume":42}]}')
        access={"http":{"timeout_seconds":1,"user_agent":"fixture"},
            "twelve_data_basic":{"base_url":"https://fixture.invalid","time_series_path":"/time_series",
                                 "interval_daily":"1day"}}
        with mock.patch.object(base.urllib.request,"urlopen",return_value=Response(raw)) as transport:
            rows=base.fetch_twelve_daily("ABC","fixture",access,outputsize=2,strict_scheduled_wire=True)
        self.assertEqual(transport.call_count,1)
        self.assertEqual(rows.invalid_numeric_dates,{"2026-11-20"})
        self.assertEqual([r for r in rows if r["trade_date"]=="2026-11-23"][0]["volume"],42.0)


if __name__ == "__main__":
    unittest.main()
