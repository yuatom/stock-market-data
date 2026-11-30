"""Prepare a private OHLC staging record from an immutable retained daily observation.

The input reference is provided by the caller. This module does not confer
rights, verify a publication approval, fetch data, or write production refs.
"""
import base64
from decimal import Decimal, InvalidOperation

from scripts import retained_price_only_slots as slots
from scripts.reviewed_equity_calendar import scheduled_close
from scripts.secondary_daily_adapter import normalize_eodhd_regular_ohlc_candidate

_LISTINGS = {"SPY": "ARCX", "SOXX": "XNMS"}


def build(raw, *, source_commit, source_blob, symbol, mic, trade_date):
    """Validate the old observation and return an explicitly non-authoritative record."""
    try:
        if (not slots.oid(source_commit) or not slots.oid(source_blob)
                or type(raw) is not bytes or not 0 < len(raw) < 48000
                or slots.blob(raw) != source_blob or not _LISTINGS.get(symbol)
                or mic != _LISTINGS[symbol]):
            raise ValueError
        end = scheduled_close(trade_date)
        if end not in ("13:00", "16:00"):
            raise ValueError
        identity = dict(symbol=symbol, mic=mic, asset_class="etf", currency="USD",
                        session="regular", trade_date=trade_date)
        expected = identity | dict(
            basis=slots.AS_TRADED, provider_symbol=symbol + ".US", provider_identity="eodhd",
            kind="licensed_regular_daily_price_observation", schema_version=2, scheduled_close_et=end)
        obj = slots.parse(raw)
        if type(obj) is not dict or type(obj.get("schema_version")) is not int:
            raise ValueError
        if any(obj.get(key) != value for key,value in expected.items()):
            raise ValueError
        encoded = obj["body_base64"]
        body = base64.b64decode(encoded, validate=True)
        if base64.b64encode(body).decode("ascii") != encoded:
            raise ValueError
        prices = normalize_eodhd_regular_ohlc_candidate(
            body, requested_provider_symbol=expected["provider_symbol"], trade_date=trade_date)["ohlc"]
        if type(obj["close_decimal"]) is not str or Decimal(obj["close_decimal"]) != Decimal(prices["close"]):
            raise ValueError
        return identity | dict(
            kind="retained_regular_ohlc_staging", schema_version=1, source_id="eodhd_eod",
            basis="provider_unadjusted_regular_ohlc", scheduled_close_et=end, ohlc=prices,
            source=dict(commit=source_commit, blob=source_blob), production_eligible=False)
    except (ValueError, TypeError, KeyError, InvalidOperation, RecursionError):
        raise ValueError("retained regular OHLC staging refused") from None
