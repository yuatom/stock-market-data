"""Regression tests for the actual live Close entrypoint and persisted inputs."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import collect_market_data as entry
import collection_universe as universe_owner
import market_data_collection as runtime


class LiveCloseRetrySelectionTest(unittest.TestCase):
    DATE = "2026-10-07"
    ELIGIBLE = [("SPY", "etf"), ("XLE", "etf")]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name)
        self.snapshot_number = 0

    def fact(self, symbol, stamp="2026-10-07T15:59:00-04:00"):
        return {"symbol": symbol, "asset_class": "etf", "session": "regular",
                "event_time": stamp, "source_timestamp": stamp,
                "last_sale": 100.0, "reported_volume": 1.0}

    def snapshot(self, facts_by_symbol, missing=(), *, provider=runtime.NASDAQ,
                 feed="nasdaq_public_chart_last_sale_volume_v1"):
        self.snapshot_number += 1
        refs = []
        for symbol, facts in facts_by_symbol.items():
            path, blob = runtime.write_capture(
                self.store, trade_date=self.DATE, session="regular",
                provider=provider, capture_id=f"close-{symbol.lower()}-test-{self.snapshot_number}",
                generated_at="2026-10-07T16:00:05-04:00",
                actual_data_cutoff="2026-10-07T15:59:00-04:00",
                window={"start": "15:45", "end": "16:00"},
                feed_scope=feed,
                qualified_facts=facts, missing_symbols=[],
            )
            refs.append({"path": path, "blob_sha": blob,
                         "kind": "regular_intraday_capture", "window": "15:45-16:00",
                         "provider": provider, "symbol": symbol})
        runtime.write_snapshot(
            self.store, stage="close", trade_date=self.DATE, snapshot_id=f"close-test-{self.snapshot_number}",
            generated_at=f"2026-10-07T16:00:{10+self.snapshot_number:02d}-04:00", data_refs=refs,
            coverage={}, missing=list(missing),
            target_window={"start": "15:45", "end": "16:00"},
            actual_data_cutoff="2026-10-07T15:59:00-04:00",
        )
        return refs

    def selection(self):
        return entry._live_close_retry_symbols(self.store, self.DATE, self.ELIGIBLE)

    def invocation_args(self, mode):
        return ["--mode", mode, "--trade-date", self.DATE,
                "--store-root", str(self.store),
                "--universe", str(ROOT / "config/collection-universe.json"),
                "--config", str(ROOT / "config/market-data-store.yaml"),
                "--access-config", str(ROOT / "config/market-data-collector-access.yaml")]

    def invoke(self, mode):
        with mock.patch.object(runtime, "collect_regular_window", return_value={}) as collect:
            with contextlib.redirect_stdout(io.StringIO()):
                result = entry._run_live_close(self.invocation_args(mode))
        return result, collect

    def test_cold_retry_uses_actual_full_live_close_universe(self):
        universe = universe_owner.load_collection_universe(ROOT / "config/collection-universe.json")
        expected = sorted(symbol for symbol, _asset in entry._live_close_universe(universe))
        sectors = set(universe_owner.sector_symbols(universe))
        self.assertTrue(sectors)
        for mode in ("close_retry", "close_final"):
            with self.subTest(mode=mode):
                result, collect = self.invoke(mode)
                self.assertEqual(result, 0)
                self.assertEqual(collect.call_args.kwargs["symbols_override"], expected)
                self.assertTrue(sectors <= set(collect.call_args.kwargs["symbols_override"]))

    def test_empty_advisory_cache_cannot_suppress_absent_snapshot(self):
        runtime._write_close_state(self.store, self.DATE, "close", [])
        for mode in ("close_retry", "close_final"):
            with self.subTest(mode=mode):
                _result, collect = self.invoke(mode)
                self.assertTrue(collect.called)
                self.assertTrue(collect.call_args.kwargs["symbols_override"])

    def test_older_scope_snapshot_does_not_erase_sector_requirement(self):
        self.snapshot({"SPY": [self.fact("SPY")]})
        self.assertEqual(self.selection(), ["XLE"])

    def test_stale_cache_does_not_refetch_qualified_partial_capture(self):
        self.snapshot({symbol: [self.fact(symbol)] for symbol, _asset in self.ELIGIBLE})
        runtime._write_close_state(self.store, self.DATE, "close", ["SPY", "XLE"])
        self.assertEqual(self.selection(), [])

    def test_morning_capture_does_not_resolve_close_window(self):
        self.snapshot({"SPY": [self.fact("SPY", "2026-10-07T10:29:00-04:00")],
                       "XLE": [self.fact("XLE")]})
        self.assertEqual(self.selection(), ["SPY"])

    def test_timestamp_and_session_qualification_preserved(self):
        invalid = ["2026-10-06T15:59:00-04:00", "2026-10-07T16:00:00-04:00",
                   "2026-10-07T15:44:59-04:00", "2026-10-07T15:59:00", "invalid"]
        for stamp in invalid:
            with self.subTest(stamp=stamp):
                self.snapshot({"SPY": [self.fact("SPY", stamp)]})
                self.assertEqual(self.selection(), ["SPY", "XLE"])
        fact = self.fact("SPY")
        fact["session"] = "premarket"
        self.snapshot({"SPY": [fact]})
        self.assertEqual(self.selection(), ["SPY", "XLE"])

    def test_window_start_and_equivalent_utc_are_qualified(self):
        for stamp in ("2026-10-07T15:45:00-04:00", "2026-10-07T19:59:00Z"):
            with self.subTest(stamp=stamp):
                self.snapshot({"SPY": [self.fact("SPY", stamp)]})
                self.assertEqual(self.selection(), ["XLE"])

    def test_partial_captures_do_not_splice_or_trigger_requests_but_keep_proof(self):
        parts = {
            "SPY": [self.fact("SPY", f"2026-10-07T15:{minute:02d}:00-04:00")
                    for minute in range(45, 58)],
            "XLE": [self.fact("XLE", f"2026-10-07T15:{minute:02d}:00-04:00")
                    for minute in (45, 47, 56, 59)],
        }
        first = self.snapshot(parts)
        second = self.snapshot({"SPY": [self.fact("SPY", f"2026-10-07T15:{minute:02d}:00-04:00")
                                        for minute in (58, 59)]})
        runtime.write_snapshot(
            self.store, stage="close", trade_date=self.DATE, snapshot_id="synthetic-two-pieces",
            generated_at="2026-10-07T16:00:20-04:00", data_refs=first+second,
            coverage={}, missing=[], target_window={"start": "15:45", "end": "16:00"},
            actual_data_cutoff="2026-10-07T15:59:00-04:00",
        )
        for mode in ("close_retry", "close_final"):
            output = io.StringIO()
            before = {p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}
            with (self.subTest(mode=mode), mock.patch.object(entry, "_live_close_universe", return_value=self.ELIGIBLE),
                  mock.patch.object(entry, "_settlement_gate_result", return_value=None),
                  mock.patch.object(entry, "_wait_until_regular_stage_cutoff"),
                  mock.patch.object(entry, "_ensure_predecessors"),
                  mock.patch.object(runtime, "fetch_nasdaq_regular") as nasdaq,
                  mock.patch.object(runtime, "fetch_twelve_regular") as twelve,
                  mock.patch.object(entry, "_build_metric_proof_if_applicable") as proof,
                  contextlib.redirect_stdout(output)):
                self.assertEqual(entry.cli(self.invocation_args(mode)), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "partial_window_no_supplement_authority")
            self.assertEqual(result["close_retry_attempt_state"], "not_attempted")
            self.assertEqual((result["retained_close_full_count"], result["retained_close_partial_count"],
                              result["retained_close_empty_count"]), (0, 2, 0))
            nasdaq.assert_not_called()
            twelve.assert_not_called()
            proof.assert_called_once_with(self.invocation_args(mode))
            self.assertEqual({p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}, before)

    def test_timestamps_without_positive_prices_stay_partial_without_retries(self):
        priced = [self.fact("SPY", f"2026-10-07T15:{minute:02d}:00-04:00")
                  for minute in range(45, 60)]
        for bad in (None, 0.0, -1.0):
            with self.subTest(bad=bad):
                rows = [dict(fact) for fact in priced]
                if bad is None:
                    for fact in rows:
                        del fact["last_sale"]
                else:
                    rows[-1]["last_sale"] = bad
                self.snapshot({"SPY": rows})
                self.assertEqual(entry._live_close_retry_coverage(self.store, self.DATE, self.ELIGIBLE),
                                 dict(full=[], partial=["SPY"], empty=["XLE"]))
        self.snapshot({"SPY": priced})
        self.assertEqual(entry._live_close_retry_coverage(self.store, self.DATE, self.ELIGIBLE),
                         dict(full=["SPY"], partial=[], empty=["XLE"]))

    def test_twelve_requires_complete_positive_ohlc_and_matching_feed_for_full(self):
        priced = []
        for minute in range(45, 60):
            fact = self.fact("SPY", f"2026-10-07T15:{minute:02d}:00-04:00")
            del fact["last_sale"]
            priced.append(dict(fact, open=10, high=12, low=9, close=11))
        feed = "twelve_data_basic_us_equities_limited_realtime_coverage"
        invalid = [dict(fact) for fact in priced]
        invalid[-1]["high"] = 10
        for facts, scoped_feed in ((invalid, feed), (priced, "wrong-feed")):
            self.snapshot({"SPY": facts}, provider=runtime.TWELVE, feed=scoped_feed)
            self.assertEqual(entry._live_close_retry_coverage(self.store, self.DATE, self.ELIGIBLE),
                             dict(full=[], partial=["SPY"], empty=["XLE"]))
        self.snapshot({"SPY": priced}, provider=runtime.TWELVE, feed=feed)
        self.assertEqual(entry._live_close_retry_coverage(self.store, self.DATE, self.ELIGIBLE),
                         dict(full=["SPY"], partial=[], empty=["XLE"]))

    def test_attempted_empty_target_preserves_proof_refresh_even_without_snapshot(self):
        self.snapshot({"SPY": [self.fact("SPY")]}, missing=["XLE"])
        result = {"mode": "close_final", "status": "no_new_qualified_facts", "snapshot_written": False}
        with (mock.patch.object(entry, "_live_close_universe", return_value=self.ELIGIBLE),
              mock.patch.object(entry, "_settlement_gate_result", return_value=None),
              mock.patch.object(entry, "_wait_until_regular_stage_cutoff"),
              mock.patch.object(entry, "_ensure_predecessors"),
              mock.patch.object(runtime, "collect_regular_window", return_value=result) as collect,
              mock.patch.object(entry, "_build_metric_proof_if_applicable") as proof,
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(entry.cli(self.invocation_args("close_final")), 0)
        self.assertEqual(collect.call_args.kwargs["symbols_override"], ["XLE"])
        proof.assert_called_once_with(self.invocation_args("close_final"))

    def test_capture_blob_mismatch_remains_failure(self):
        refs = self.snapshot({"SPY": [self.fact("SPY")]})
        path = self.store / refs[0]["path"]
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(RuntimeError):
            self.selection()

    def test_snapshot_blob_mismatch_remains_failure(self):
        self.snapshot({"SPY": [self.fact("SPY")]})
        pointer_path = self.store / f"snapshots/{self.DATE[:7]}/{self.DATE}/close/latest.json"
        pointer = json.loads(pointer_path.read_text())
        path = self.store / pointer["snapshot_path"]
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(RuntimeError):
            self.selection()

    def test_conflicting_missing_hint_is_not_silently_accepted(self):
        self.snapshot({"SPY": [self.fact("SPY")]}, missing=["SPY"])
        with self.assertRaises(runtime.CoverageContractError):
            self.selection()

    def assert_persisted_hint_rejected(self, hint):
        universe = universe_owner.load_collection_universe(ROOT / "config/collection-universe.json")
        eligible = entry._live_close_universe(universe)
        self.snapshot({symbol: [self.fact(symbol)] for symbol, _asset in eligible}, missing=[hint])
        _refs, persisted_missing = entry.base._load_prior_snapshot(self.store, self.DATE, "close")
        self.assertEqual(persisted_missing, [hint])
        before = {path.relative_to(self.store): path.read_bytes()
                  for path in self.store.rglob("*") if path.is_file()}
        for mode in ("close_retry", "close_final"):
            with self.subTest(mode=mode, hint=hint):
                output = io.StringIO()
                with mock.patch.object(runtime, "collect_regular_window") as collect:
                    with contextlib.redirect_stdout(output):
                        with self.assertRaisesRegex(runtime.CoverageContractError, "Close snapshot"):
                            entry._run_live_close(self.invocation_args(mode))
                    collect.assert_not_called()
                self.assertNotIn("nothing_missing", output.getvalue())
        after = {path.relative_to(self.store): path.read_bytes()
                 for path in self.store.rglob("*") if path.is_file()}
        self.assertEqual(after, before)

    def test_lowercase_persisted_conflict_blocks_both_retry_modes(self):
        self.assert_persisted_hint_rejected("spy")

    def test_mixed_case_persisted_conflict_blocks_both_retry_modes(self):
        self.assert_persisted_hint_rejected("SpY")

    def test_out_of_scope_persisted_hint_blocks_both_retry_modes(self):
        self.assert_persisted_hint_rejected("not-in-eligible-universe")

    def test_empty_persisted_hint_blocks_both_retry_modes(self):
        self.assert_persisted_hint_rejected("")

    def test_padded_persisted_hint_is_not_trimmed_into_valid_symbol(self):
        self.assert_persisted_hint_rejected(" SPY ")

    def test_nonconflicting_lowercase_hint_keeps_absent_symbol_selection(self):
        self.snapshot({"XLE": [self.fact("XLE")]}, missing=["spy"])
        self.assertEqual(self.selection(), ["SPY"])
        universe = universe_owner.load_collection_universe(ROOT / "config/collection-universe.json")
        expected = sorted(symbol for symbol, _asset in entry._live_close_universe(universe)
                          if symbol != "XLE")
        for mode in ("close_retry", "close_final"):
            with self.subTest(mode=mode):
                result, collect = self.invoke(mode)
                self.assertEqual(result, 0)
                self.assertEqual(collect.call_args.kwargs["symbols_override"], expected)

    def test_initial_close_still_collects_full_scope(self):
        result, collect = self.invoke("close")
        self.assertEqual(result, 0)
        self.assertIsNone(collect.call_args.kwargs["symbols_override"])

    def test_nonclose_modes_do_not_enter_close_repair(self):
        for mode in ("open_15m", "open_30m", "open_60m", "previous_session_eod", "historical_context_repair"):
            with self.subTest(mode=mode):
                result, collect = self.invoke(mode)
                self.assertIsNone(result)
                collect.assert_not_called()


if __name__ == "__main__":
    unittest.main()


def test_provider_boundary_denial_stops_every_retry_and_preserves_normal_close():
    case = LiveCloseRetrySelectionTest()
    case.setUp()
    try:
        for mode in ("close_retry", "close_final", "close"):
            events = []
            def permit(**values):
                events.append(("permit", values["mode"], values["trade_date"]))
                return "unverified"
            with mock.patch.object(runtime, "fetch_nasdaq_regular", side_effect=RuntimeError("offline")) as primary:
                with mock.patch.object(runtime, "fetch_twelve_regular", side_effect=RuntimeError("offline")) as backup:
                    with contextlib.redirect_stdout(io.StringIO()):
                        rc = entry._run_live_close(case.invocation_args(mode), close_retry_permit=permit)
                    if mode == "close":
                        assert rc == 0 and not events and primary.called
                    else:
                        assert rc != 0 and events == [("permit", mode, case.DATE)]
                        primary.assert_not_called()
                        backup.assert_not_called()
    finally:
        case.doCleanups()


def test_no_gap_retry_never_acquires_permit():
    case = LiveCloseRetrySelectionTest()
    case.setUp()
    try:
        with mock.patch.object(entry, "_live_close_retry_coverage", return_value={
            "full": ["SPY"], "partial": [], "empty": []
        }):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = entry._run_live_close(case.invocation_args("close_retry"),
                                           close_retry_permit=mock.Mock(side_effect=AssertionError))
        assert rc == 0
    finally:
        case.doCleanups()


def test_before_boundary_failure_does_not_spend_retry_then_provider_is_fenced():
    case = LiveCloseRetrySelectionTest()
    case.setUp()
    try:
        events = []
        def permit(**values):
            events.append(("permit", values["target_symbols"]))
            return "reserved"
        def provider(*args):
            events.append(("primary", args[0]))
            raise RuntimeError("offline")
        with mock.patch.object(runtime, "fetch_nasdaq_regular", side_effect=provider):
            with mock.patch.object(runtime, "fetch_twelve_regular", side_effect=RuntimeError("offline")):
                with mock.patch.object(entry, "_live_close_retry_coverage", return_value={
                    "full": [], "partial": [], "empty": ["NOT-AN-ELIGIBLE-SYMBOL"]
                }):
                    with unittest.TestCase().assertRaisesRegex(RuntimeError, "outside eligible"):
                        entry._run_live_close(case.invocation_args("close_retry"), close_retry_permit=permit)
                assert events == []
                with mock.patch.object(entry, "_live_close_retry_coverage", return_value={
                    "full": [], "partial": [], "empty": ["SPY"]
                }):
                    with mock.patch.object(entry, "_live_close_universe", return_value=[("SPY", "etf")]):
                        with contextlib.redirect_stdout(io.StringIO()):
                            rc = entry._run_live_close(case.invocation_args("close_final"), close_retry_permit=permit)
                assert rc == 0
                assert events == [("permit", ("SPY",)), ("primary", "SPY")]
    finally:
        case.doCleanups()


def test_fenced_cold_retry_is_no_store_no_proof_success():
    case = LiveCloseRetrySelectionTest()
    case.setUp()
    try:
        with (
            mock.patch.object(runtime, "fetch_nasdaq_regular") as provider,
            mock.patch.object(entry, "_build_metric_proof_if_applicable") as proof,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            assert entry.cli(case.invocation_args("close_retry"), close_symbol_permit=lambda **_: "existing") == 0
        provider.assert_not_called()
        proof.assert_not_called()
        report = json.loads(output.getvalue())
        assert report["status"] == "close_symbols_already_fenced"
        assert report["close_symbol_fenced_skip_count"] > 0
        assert not list(case.store.rglob("*"))
    finally:
        case.doCleanups()


def test_fenced_scheduled_initial_close_still_calls_unoccupied_symbol():
    case = LiveCloseRetrySelectionTest()
    case.setUp()
    called = []
    try:
        def decision(**values):
            symbol, = values["target_symbols"]
            return "existing" if symbol == "SPY" else "reserved"
        def primary(symbol, *_):
            called.append(symbol)
            return [], {}
        with (
            mock.patch.object(entry, "_live_close_universe", return_value=case.ELIGIBLE),
            mock.patch.object(runtime, "fetch_nasdaq_regular", side_effect=primary),
            mock.patch.object(runtime, "fetch_twelve_regular", return_value=([], {})) as fallback,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            assert entry._run_live_close(case.invocation_args("close"), close_symbol_permit=decision) == 0
        assert called == ["XLE"]
        assert [call.args[0] for call in fallback.call_args_list] == ["XLE"]
        assert json.loads(output.getvalue())["close_symbol_fenced_skip_count"] == 1
    finally:
        case.doCleanups()


def test_unverified_cold_retry_is_visible_failure_without_store_or_transport():
    case = LiveCloseRetrySelectionTest()
    case.setUp()
    try:
        with (
            mock.patch.object(runtime, "fetch_nasdaq_regular") as provider,
            mock.patch.object(entry, "_build_metric_proof_if_applicable") as proof,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            assert entry.cli(case.invocation_args("close_retry"), close_symbol_permit=lambda **_: "unverified") == 78
        provider.assert_not_called()
        proof.assert_not_called()
        assert json.loads(output.getvalue())["status"] == "close_symbol_permit_unverified"
        assert not list(case.store.rglob("*"))
    finally:
        case.doCleanups()


def test_cutover_blocks_only_enrolled_live_historical_repair(monkeypatch):
    args = ["--mode", "historical_context_repair", "--trade-date"]
    with mock.patch.object(runtime, "main", return_value=0) as historical:
        monkeypatch.setenv("CLOSE_RETRY_CUTOVER", "2026-11-30@" + "1"*40)
        assert entry.cli(args + ["2026-11-30"]) == 78
        historical.assert_not_called()
        assert entry.cli(args + ["2026-11-27"]) == 0
        historical.assert_called_once()
        monkeypatch.delenv("CLOSE_RETRY_CUTOVER")
        assert entry.cli(args + ["2026-11-30"]) == 0
