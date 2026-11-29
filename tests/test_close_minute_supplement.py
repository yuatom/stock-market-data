import copy
import json
import unittest

from close_minute_supplement import assess

DAY = "2026-11-27"
START, END = "12:45", "13:00"
SYMBOL = "XYZ"
FEED = "twelve_data_basic_us_equities_limited_realtime_coverage"
P = "twelve_data_basic"
LISTING = {"currency": "USD", "exchange": "NASDAQ", "mic_code": "XNAS", "type": "Common Stock"}
META = {"symbol": SYMBOL, "interval": "1min", "exchange_timezone": "America/New_York", **LISTING}


def row(n):
    return {"datetime": f"{DAY} 12:{n:02}:00", "open": "12.01", "high": "12.02",
            "low": "12.00", "close": "12.01", "volume": "1"}


def incumbent():
    return {"trade_date": DAY, "session": "regular", "provider": P, "feed_scope": FEED,
            "window": {"start": START, "end": END}, "qualified_facts": [
                dict(row(n), event_time=f"{DAY}T12:{n:02}:00-05:00",
                     source_timestamp=f"{DAY}T17:{n:02}:00Z", symbol=SYMBOL, session="regular",
                     source_contract="twelve_data_basic_regular_1min_v1")
                for n in (45, 48, 59)]}


def run(rows, prior=None, meta=None, **scope):
    doc = {"meta": meta if meta is not None else META, "values": rows}
    if scope.get("status", "ok") is not None:
        doc["status"] = scope.get("status", "ok")
    return assess(prior if prior is not None else incumbent(), json.dumps(doc).encode(),
                  symbol=SYMBOL, expected_listing=scope.get("expected_listing", LISTING), trade_date=DAY,
                  start_et=scope.get("start_et", START), end_et=scope.get("end_et", END))


class CloseSupplement(unittest.TestCase):
    def test_full_single_response_and_nonmutating_replacement(self):
        old = incumbent()
        copy_before = copy.deepcopy(old)
        result = run([row(n) for n in range(45, 60)], old)
        self.assertEqual(old, copy_before)
        self.assertEqual(len(result.new_minutes), 12)
        self.assertEqual(len(result.replacement_facts), 15)
        self.assertEqual(result.remaining_unknown, ())
        self.assertEqual(result.replacement_facts[0]["event_time"], f"{DAY}T12:45:00-05:00")

    def test_only_new_minutes_is_not_replacement_even_if_union_complete(self):
        result = run([row(n) for n in range(45, 60) if n not in {45, 48, 59}])
        self.assertEqual(len(result.new_minutes), 12)
        self.assertEqual(result.replacement_facts, ())
        self.assertEqual(result.remaining_unknown, ())

    def test_missing_rows_stay_unknown_and_noop_is_not_a_replacement(self):
        result = run([row(45), row(48), row(59)])
        self.assertEqual(len(result.remaining_unknown), 12)
        self.assertEqual(result.new_minutes, ())
        self.assertEqual(result.replacement_facts, ())
        self.assertEqual(len(run([]).remaining_unknown), 12)

    def test_rejects_ambiguous_and_wrong_provenance(self):
        bad_date = dict(row(47), datetime="2026-11-26 12:47:00")
        boundary = dict(row(47), datetime=f"{DAY} 13:00:00")
        bad_overlap = dict(row(48), close="12.02")
        bad_volume = dict(row(48), volume="2")
        for rows in ([row(46), row(46)], [bad_date], [boundary], [bad_overlap], [bad_volume],
                     [dict(row(46), open="NaN")], [dict(row(46), high="11.00")]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                run(rows)
        with self.assertRaises(ValueError):
            run([], meta={"symbol": "OTHER", "interval": "1min"})
        with self.assertRaises(ValueError):
            run([], start_et="15:45", end_et="16:00")

    def test_absent_volume_not_synthesized_and_retained_session_must_match(self):
        n = row(46)
        del n["volume"]
        result = run([n])
        self.assertNotIn("volume", result.new_minutes[0])
        old = incumbent()
        old["qualified_facts"][0]["source_timestamp"] = f"{DAY}T15:45:00-05:00"
        with self.assertRaises(ValueError):
            run([n], old)

    def test_rejects_implicit_timezone_status_listing_and_numeric_rounding(self):
        for key in ("exchange_timezone", "currency", "exchange", "mic_code", "type"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                run([row(46)], meta={k: v for k, v in META.items() if k != key})
        for label, kwargs in (("wrong-listing", {"meta": dict(META, mic_code="XNYS")}),
                              ("missing-status", {"status": None}), ("numeric", {})):
            with self.subTest(label=label), self.assertRaises(ValueError):
                run([dict(row(48), close=12.01) if label == "numeric" else row(46)], **kwargs)

    def test_no_candidate_without_independent_listing_descriptor(self):
        for descriptor in (None, {}, {"currency": "USD"}, dict(LISTING, extra="X")):
            with self.subTest(descriptor=descriptor), self.assertRaisesRegex(ValueError, "validated exact listing"):
                run([row(46)], expected_listing=descriptor)


    def test_provider_reported_zero_is_distinct_from_absent_or_invalid_volume(self):
        sample=run([dict(row(47),volume='0')])
        self.assertEqual(sample.new_minutes[0]['volume'],0)
        with self.assertRaises(ValueError):
            run([dict(row(47),volume='-1')])
        absent=dict(row(47));del absent['volume']
        self.assertNotIn('volume',run([absent]).new_minutes[0])
