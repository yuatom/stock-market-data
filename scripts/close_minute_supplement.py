"""Offline selection for historical same-provider Close partials, not a writer.

Call only with a previously verified Store capture and exact response bytes
authenticated by the maintenance owner. Before any HTTP, that owner must
durably reserve a bounded attempt under the current New York accounting day,
not the historical target day, using the existing serialized Store lane.
This function cannot authorize a request, prove origin, or publish a capture.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import math

from close_session_window import candidate_close_window
from market_data_collection import ET, TWELVE, _fact_timestamp, _minute_grid
from raw_response_evidence import MAX_RAW_BYTES, _load
from reviewed_equity_calendar import scheduled_close

FEED = "twelve_data_basic_us_equities_limited_realtime_coverage"
CONTRACT = "twelve_data_basic_regular_1min_v1"
PRICE_FIELDS = ("open", "high", "low", "close")
LISTING_FIELDS = frozenset({"currency", "exchange", "mic_code", "type"})


@dataclass(frozen=True)
class Assessment:
    new_minutes: tuple
    remaining_unknown: tuple
    replacement_facts: tuple  # Only a complete single authenticated response, never a union.


def _fingerprint(row, *, raw_wire=False):
    if raw_wire and any(type(row.get(k)) is not str for k in PRICE_FIELDS
                        + (("volume",) if "volume" in row else ())):
        # Do not let json.loads round a bare number before exact comparison.
        raise ValueError("Twelve raw OHLCV must use decimal strings")
    try:
        prices = tuple(Decimal(str(row[k])) for k in PRICE_FIELDS)
        volume = Decimal(str(row["volume"])) if "volume" in row else None
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("invalid OHLCV") from exc
    values = prices + ((volume,) if volume is not None else ())
    if not all(v.is_finite() and math.isfinite(float(v)) and Decimal(str(float(v))) == v for v in values):
        raise ValueError("unrepresentable OHLCV")
    o, h, l, c = prices
    if not 0 < l <= min(o, c) <= max(o, c) <= h or (volume is not None and volume < 0):
        raise ValueError("invalid OHLCV")
    return prices + (volume,)


def assess(incumbent, raw, *, symbol, expected_listing, trade_date, start_et, end_et):
    """Compare exact bars, not proof of venue identity or of no trade.

    expected_listing must come from the same independently validated listing
    binding for the incumbent, authorization and actual request, not from
    response metadata or the caller's unverified claim. The legacy fallback
    does not supply that prerequisite. Missing response identity is no candidate.
    """
    if (type(expected_listing) is not dict or expected_listing.keys() != LISTING_FIELDS
            or any(type(v) is not str or not v.strip() for v in expected_listing.values())):
        raise ValueError("independently validated exact listing required")
    window = {"start": start_et, "end": end_et}
    if scheduled_close(trade_date) != end_et or candidate_close_window(trade_date) != window:
        raise ValueError("not a reviewed Close window")
    expected = _minute_grid(trade_date, start_et, end_et)
    if (incumbent.get("provider") != TWELVE or incumbent.get("feed_scope") != FEED
            or incumbent.get("session") != "regular" or incumbent.get("trade_date") != trade_date
            or incumbent.get("window") != window or not isinstance(incumbent.get("qualified_facts"), list)):
        raise ValueError("wrong incumbent capture scope")
    retained = {}
    for fact in incumbent["qualified_facts"]:
        if (not isinstance(fact, dict) or fact.get("symbol") != symbol or fact.get("session") != "regular"
                or fact.get("source_contract") != CONTRACT):
            raise ValueError("wrong incumbent fact scope")
        event = _fact_timestamp({"event_time": fact.get("event_time")}, trade_date, start_et, end_et)
        source = _fact_timestamp({"event_time": fact.get("source_timestamp")}, trade_date, start_et, end_et)
        if event is None or source != event or event.isoformat() not in expected or event.isoformat() in retained:
            raise ValueError("invalid or duplicate incumbent minute")
        retained[event.isoformat()] = _fingerprint(fact)
    if not retained or set(retained) == expected:
        raise ValueError("only a genuine partial capture is eligible")

    doc = _load(raw, MAX_RAW_BYTES)
    meta = doc.get("meta") if isinstance(doc, dict) else None
    if (not isinstance(meta, dict) or meta.get("symbol") != symbol or meta.get("interval") != "1min"
            or meta.get("exchange_timezone") != ET.key
            or any(meta.get(k) != v for k, v in expected_listing.items())
            or doc.get("status") != "ok" or not isinstance(doc.get("values"), list)):
        raise ValueError("wrong Twelve response scope")
    received = {}
    for row in doc["values"]:
        try:
            stamp = datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid Twelve minute timestamp") from exc
        minute = stamp.isoformat()
        if stamp.strftime("%Y-%m-%d %H:%M:%S") != row["datetime"] or minute not in expected or minute in received:
            raise ValueError("out-of-scope or duplicate Twelve minute")
        fingerprint = _fingerprint(row, raw_wire=True)
        if minute in retained and retained[minute] != fingerprint:
            raise ValueError("overlapping Twelve minute conflicts with retained bytes")
        received[minute] = {
            "symbol": symbol, "session": "regular", "source_contract": CONTRACT,
            "event_time": minute, "source_timestamp": minute,
            **{k: float(v) for k, v in zip((*PRICE_FIELDS, "volume"), fingerprint) if v is not None},
        }
    return Assessment(
        tuple(received[m] for m in sorted(received.keys() - retained.keys())),
        tuple(sorted(expected - retained.keys() - received.keys())),
        tuple(received[m] for m in sorted(received)) if received.keys() == expected else (),
    )
