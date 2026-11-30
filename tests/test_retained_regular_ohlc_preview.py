import base64
import json
import unittest

from scripts import retained_price_only_slots as slots

DAY = "2026-11-27"
HEAD = "a" * 40
BODY = b'[{"date":"2026-11-27","open":509.01,"high":511.02,"low":508,"close":510,"volume":1200}]'


def wrapper(symbol="SPY", mic="ARCX", **override):
    return slots.encode(dict(symbol=symbol,mic=mic,trade_date=DAY,asset_class="etf",currency="USD",
        provider_symbol=symbol+".US",provider_identity="eodhd",session="regular",basis=slots.AS_TRADED,
        scheduled_close_et="13:00",close_decimal="510",kind="licensed_regular_daily_price_observation",
        schema_version=2,body_base64=base64.b64encode(BODY).decode()) | override)


class Preview(unittest.TestCase):
    def record(self, raw, symbol="SPY", mic="ARCX", *, ref=None):
        from scripts.retained_regular_ohlc_preview import build
        return build(raw,source_commit=HEAD,source_blob=ref or slots.blob(raw),
                     symbol=symbol,mic=mic,trade_date=DAY)

    def test_keeps_price_separate_from_scalar_and_volume(self):
        for symbol,mic in (("SPY","ARCX"),("SOXX","XNMS")):
            raw=wrapper(symbol,mic)
            row=self.record(raw,symbol,mic)
            self.assertEqual(row["ohlc"],dict(open="509.01",high="511.02",low="508",close="510"))
            self.assertEqual(row["source"],dict(commit=HEAD,blob=slots.blob(raw)))
            self.assertEqual(row["scheduled_close_et"],"13:00")
            self.assertFalse(row["production_eligible"])
            self.assertNotIn("volume",row)
            self.assertNotIn("close_decimal",row)

    def test_rejects_mutation_wrong_identity_and_cutoff(self):
        for raw in (wrapper(mic="XNMS"), wrapper(close_decimal="509"),
                    wrapper(trade_date="2026-11-25"),wrapper(scheduled_close_et="16:00"),
                    wrapper(body_base64="broken!")):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                self.record(raw)
        with self.assertRaises(ValueError):
            self.record(wrapper(),ref="b"*40)


if __name__ == "__main__":
    unittest.main()
