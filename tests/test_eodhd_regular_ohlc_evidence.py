"""Offline parsed-price evidence only; no transport or admission."""
import unittest

from scripts import secondary_daily_adapter as adapter


class EodhdRegularOhlcEvidence(unittest.TestCase):
    day = "2026-11-27"
    raw = (b'[{"date":"2026-11-27","open":132.0010,"high":135,"low":131.02,'
           b'"close":134.07,"adjusted_close":126.91,"volume":1200}]')

    def parse(self, raw=None, **overrides):
        args = {"requested_provider_symbol": "SOXX.US", "trade_date": self.day}
        return adapter.normalize_eodhd_regular_ohlc_candidate(
            self.raw if raw is None else raw, **(args | overrides))

    def test_full_prices_exact_decimals_without_volume_or_admission(self):
        case = self.parse()
        self.assertEqual(case["ohlc"], {"open":"132.0010","high":"135","low":"131.02","close":"134.07"})
        self.assertEqual(case["trade_date"], self.day)
        self.assertEqual(case["requested_provider_symbol"], "SOXX.US")
        self.assertEqual(case["identity_verification"], "request_bound_only")
        self.assertFalse(case["market_fact_authority"])
        self.assertNotIn("volume", case)
        self.assertNotIn("adjusted_close", case)
        self.assertEqual(self.parse(requested_provider_symbol="SPY.US")["requested_provider_symbol"],"SPY.US")

    def test_refuses_partial_invalid_duplicate_and_wrong_target(self):
        for broken in (
                self.raw.replace(b'"high":135,', b''),
                self.raw.replace(b'"high":135', b'"high":132'),
                self.raw.replace(b'"low":131.02', b'"low":true'),
                self.raw.replace(b'"open":132.0010', b'"open":"132.0010"'),
                self.raw.replace(b'"close":134.07', b'"close":1e-25'),
                self.raw.replace(b'"date":"2026-11-27"', b'"date":"2026-11-25"'),
                self.raw.replace(b'"volume":1200', b'"volume":NaN'),
                self.raw.replace(b'"high":135', b'"high":135,"high":136'),
                self.raw[:-1]+b','+self.raw[1:]):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                self.parse(broken)
        for symbol in ("SPY", "SPY.LSE", "SPY.US?token=fixture", "spy.us"):
            with self.subTest(symbol=symbol), self.assertRaises(ValueError):
                self.parse(requested_provider_symbol=symbol)

    def test_close_only_lane_does_not_acquire_full_ohlc_constraints(self):
        raw=b'[{"date":"2026-11-27","close":134.07}]'
        self.assertEqual(adapter.read_eodhd_unadjusted_close(
            raw,provider_symbol="SOXX.US",previous_session=self.day), "134.07")
        with self.assertRaises(ValueError):
            adapter.read_eodhd_unadjusted_close(raw,provider_symbol="SPY.US",previous_session=self.day)
        with self.assertRaises(ValueError):
            self.parse(raw)

    def test_us_composite_listing_must_match_separately_reviewed_identity(self):
        listing = [{"Code":"SPY", "Country":"USA", "Exchange":"NYSE ARCA", "Currency":"USD",
                    "Type":"ETF", "Isin":"US78462F1030"}]
        expected = {"symbol":"SPY","asset_class":"etf","mic":"ARCX","currency":"USD",
                    "isin":"US78462F1030"}
        def bind(rows, profile=expected):
            return adapter.bind_eodhd_regular_listing(
                self.parse(requested_provider_symbol="SPY.US"), rows, expected=profile)
        bound = bind(listing)
        self.assertEqual(bound["listing"],expected)
        self.assertFalse(bound["market_fact_authority"])
        self.assertEqual(bound["identity_verification"], "matches_separate_listing_observation")
        for wrong in (
                [], listing*2, [{"Code":"SPY", "Exchange":"NYSE"}],
                [dict(listing[0],Exchange="NYSE")], [dict(listing[0],Currency="CAD")],
                [dict(listing[0],Isin=None)], [dict(listing[0],Type="Common Stock")],
                [dict(listing[0],Code="QQQ")]):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                bind(wrong)
        with self.assertRaises(ValueError):
            bind(listing,expected|{"symbol":"QQQ"})
