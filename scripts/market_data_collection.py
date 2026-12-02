#!/usr/bin/env python3
"""Canonical market-data collection orchestration.

Provider primitives remain in market_data_collectors.py. This module owns the
regular-session collection path, cutoff-valid Close supported-baseline
persistence, and the narrowly authorized historical maintenance path.
Collection membership comes only from config/collection-universe.json; no
research watchlist compatibility file is authoritative here.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import collection_universe as collection
import market_data_collectors as base
from close_session_window import candidate_close_window
from market_data_store import write_capture, write_snapshot
from reviewed_equity_calendar import scheduled_close

ET = ZoneInfo("America/New_York")
NASDAQ = "nasdaq_public_intraday"
TWELVE = "twelve_data_basic"
TWELVE_REGULAR_FEED = "twelve_data_basic_us_equities_limited_realtime_coverage"
# Independent public provider listing metadata; the API exchange display
# literal must come from the actual response, never an input or this table.
REVIEWED_TWELVE_CLOSE_LISTINGS = {
    "TME": ("USD", "XNYS", "American Depositary Receipt"),
    "UUP": ("USD", "ARCX", "ETF"),
}
HISTORICAL_CONTEXT_REPAIR = "historical_context_repair"
NORMALIZED_REASON_CLASSES = (
    "success",
    "no_rows",
    "stale_rows",
    "outside_window",
    "rate_limited",
    "transport_error",
    "qualification_rejected",
    "budget_exhausted",
)


class CoverageContractError(RuntimeError):
    """Raised when coverage inputs cannot be reconciled deterministically."""


def _number(value: Any) -> float | None:
    """Return a finite parsed provider number, or None on invalid input."""
    if isinstance(value, bool) or value in (None, "", "N/A"):
        return None
    text = str(value).replace("$", "").replace(",", "").strip()
    try:
        parsed = float(text)
    except (ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _regular_source_volume(raw: Any) -> tuple[float | None, str]:
    """Do not confuse a negative or underflowed nonzero volume with reported zero."""
    if raw in (None, "", "N/A"):
        return None, "missing"
    value = _number(raw)
    if value is None:
        return None, "malformed"
    if value < 0:
        return None, "invalid"
    if value == 0:
        try:
            original = Decimal(str(raw).replace("$", "").replace(",", "").strip())
        except InvalidOperation:
            return None, "malformed"
        if not original.is_zero():
            return None, "invalid"
    return value, "reported"


def _finite_regular_fact(fact: Mapping[str, Any]) -> bool:
    """Do not admit malformed numeric facts to provider selection or Store."""
    fields = ("last_sale", "reported_volume", "open", "high", "low", "close", "volume")
    for field in fields:
        if field not in fact:
            continue
        value = fact[field]
        if isinstance(value, bool) or not isinstance(value, (float, int)):
            return False
        try:
            if not math.isfinite(value):
                return False
        except (OverflowError, TypeError, ValueError):
            return False
    return True


def _window_bounds(trade_date: str, start_et: str, end_et: str) -> tuple[datetime, datetime]:
    start = datetime.fromisoformat(f"{trade_date}T{start_et}:00").replace(tzinfo=ET)
    end = datetime.fromisoformat(f"{trade_date}T{end_et}:00").replace(tzinfo=ET)
    return start, end


def _parse_nasdaq_timestamp(value: Any) -> tuple[datetime | None, str | None]:
    try:
        raw = int(value)
    except (TypeError, ValueError):
        return None, None
    if raw > 10_000_000_000:
        seconds = raw / 1000.0
        unit = "milliseconds"
    else:
        seconds = float(raw)
        unit = "seconds"
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone(ET), unit
    except (OverflowError, OSError, ValueError):
        return None, unit


def fetch_nasdaq_regular(
    symbol: str,
    asset_class: str,
    trade_date: str,
    start_et: str,
    end_et: str,
    access: Mapping[str, Any],
    *, transport_guard=None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    spec = access["nasdaq_public_intraday"]
    url = str(spec["regular_session_endpoint_template"]).format(
        symbol=symbol,
        asset_class=asset_class,
    )
    if transport_guard is not None and transport_guard() is not True:
        raise CloseTransportHeld("Close transport authority expired before Nasdaq")
    payload = base._http_json(
        url,
        timeout=int(access["http"]["timeout_seconds"]),
        user_agent=str(access["http"]["user_agent"]),
        decimal_floats=True,
    )
    chart: Any = payload
    for token in str(spec.get("chart_array") or "data.chart").split("."):
        chart = chart.get(token) if isinstance(chart, dict) else None
    rows = chart if isinstance(chart, list) else []
    start, end = _window_bounds(trade_date, start_et, end_et)
    facts: list[dict[str, Any]] = []
    parseable = 0
    date_match = 0
    window_rows = 0
    missing_volume_rows = 0
    invalid_volume_rows = 0
    units: set[str] = set()
    sample_raw = None
    ts_field = str(spec.get("timestamp_field") or spec.get("timestamp_ms_field") or "x")
    price_field = str(spec.get("last_sale_price_field") or "y")
    volume_field = str(spec.get("reported_minute_volume_field") or "w")
    for row in rows:
        if not isinstance(row, dict):
            continue
        if sample_raw is None:
            sample_raw = row.get(ts_field)
        ts, unit = _parse_nasdaq_timestamp(row.get(ts_field))
        if unit:
            units.add(unit)
        if ts is None:
            continue
        parseable += 1
        if ts.date().isoformat() != trade_date:
            continue
        date_match += 1
        if not (start <= ts < end):
            continue
        window_rows += 1
        price = _number(row.get(price_field))
        volume, volume_status = _regular_source_volume(row.get(volume_field))
        if volume_status == "malformed":
            invalid_volume_rows += 1
            continue
        if price is None:
            continue
        if volume_status == "missing":
            missing_volume_rows += 1
        elif volume_status == "invalid":
            invalid_volume_rows += 1
        facts.append(
            {
                "symbol": symbol,
                "asset_class": asset_class,
                "session": "regular",
                "event_time": ts.isoformat(),
                "source_timestamp": ts.isoformat(),
                "last_sale": price,
                **({"reported_volume": volume} if volume is not None else {}),
                "source_contract": str(spec.get("source_contract") or "nasdaq_public_chart_last_sale_volume_v1"),
            }
        )
    facts.sort(key=lambda x: x["event_time"])
    return facts, {
        "provider": NASDAQ,
        "url": url,
        "raw_row_count": len(rows),
        "timestamp_parseable_count": parseable,
        "trade_date_match_count": date_match,
        "window_row_count": window_rows,
        "missing_volume_row_count": missing_volume_rows,
        "invalid_volume_row_count": invalid_volume_rows,
        "target_window_match_count": len(facts),
        "sample_raw_timestamp": sample_raw,
        "detected_timestamp_units": sorted(units),
    }


def _twelve_wire_listing(payload, symbol, spec, provider_key):
    semantics = spec.get("intraday_semantics")
    if (type(payload) is not base._ExactUnambiguousJSON
            or symbol not in REVIEWED_TWELVE_CLOSE_LISTINGS
            or spec.get("provider_identity") != TWELVE
            or spec.get("base_url") != "https://api.twelvedata.com"
            or spec.get("time_series_path") != "/time_series"
            or spec.get("interval_intraday") != "1min" or spec.get("intraday_timezone") != ET.key
            or spec.get("intraday_prepost") is not False or not isinstance(semantics, Mapping)
            or semantics.get("feed_scope") != TWELVE_REGULAR_FEED
            or semantics.get("regular_session_only") is not True
            or payload.get("status") != "ok"):
        return None
    meta = payload.get("meta")
    if (not isinstance(meta, Mapping) or meta.get("symbol") != symbol
            or meta.get("interval") != "1min" or meta.get("exchange_timezone") != ET.key
            or tuple(meta.get(k) for k in ("currency", "mic_code", "type"))
            != REVIEWED_TWELVE_CLOSE_LISTINGS[symbol]):
        return None
    exchange = meta.get("exchange")
    if (not isinstance(exchange, str) or not exchange or len(exchange) > 31
            or exchange != exchange.strip() or not exchange.isascii()
            or not all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -" for c in exchange)
            or provider_key in exchange):
        return None
    return {k: meta[k] for k in ("currency", "mic_code", "type", "exchange")}


def fetch_twelve_regular(
    symbol: str,
    asset_class: str,
    trade_date: str,
    start_et: str,
    end_et: str,
    *,
    store_root: Path,
    config: Mapping[str, Any],
    access: Mapping[str, Any],
    capture_listing: bool = False,
    transport_guard=None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    spec = access["twelve_data_basic"]
    key = os.environ.get(str(spec.get("api_key_env") or "TWELVE_DATA_API_KEY"))
    if not key:
        return [], {"provider": TWELVE, "status": "secret_missing"}
    budget = config["collector"]["budgets"]["twelve_data_basic"]
    base.wait_for_twelve_budget(
        store_root,
        trade_date,
        per_day=int(budget["hard_credits_per_day"]),
        per_minute=int(budget["hard_credits_per_minute"]),
    )
    params = urllib.parse.urlencode(
        {
            "symbol": symbol,
            "interval": str(spec.get("interval_intraday") or "1min"),
            "start_date": f"{trade_date} {start_et}:00",
            "end_date": f"{trade_date} {end_et}:00",
            "timezone": str(spec.get("intraday_timezone") or "America/New_York"),
            "prepost": "false",
            "order": "asc",
            "outputsize": int(spec.get("intraday_outputsize") or 90),
            "format": "JSON",
            "apikey": key,
        }
    )
    url = f"{spec['base_url']}{spec['time_series_path']}?{params}"
    if transport_guard is not None and transport_guard() is not True:
        raise CloseTransportHeld("Close transport authority expired while waiting for Twelve")
    payload = base._http_json(
        url,
        timeout=int(access["http"]["timeout_seconds"]),
        user_agent=str(access["http"]["user_agent"]),
        decimal_floats=True,
        observe_regular_identity=True,
        **({"track_final_identity": True} if capture_listing and symbol in REVIEWED_TWELVE_CLOSE_LISTINGS else {}),
    )
    base.consume_twelve_credit(
        store_root,
        trade_date,
        amount=1,
        per_day=int(budget["hard_credits_per_day"]),
        per_minute=int(budget["hard_credits_per_minute"]),
    )
    # The parser labels rows with the requested symbol. Do not let an explicit
    # contradiction in the response overwrite a valid single-provider window.
    # The unguarded adapter has also accepted responses with no metadata; this
    # check does not make such a legacy response a reviewed listing witness.
    if isinstance(payload, base._AmbiguousRegularIdentityJSON):
        return [], {"provider": TWELVE, "status": "provider_metadata_rejected"}
    meta = payload.get("meta")
    if meta is not None:
        expected = {"symbol": symbol, "interval": str(spec.get("interval_intraday") or "1min")}
        if not isinstance(meta, Mapping) or any(k in meta and meta[k] != v for k, v in expected.items()):
            return [], {"provider": TWELVE, "status": "provider_metadata_rejected"}
    facts, diag = parse_twelve_regular(payload,symbol,asset_class,trade_date,start_et,end_et)
    listing = _twelve_wire_listing(payload,symbol,spec,key)
    if listing is not None:
        # Transient, sanitized witness; collection removes before diagnostics.
        diag["_wire_source_listing"] = listing
    return facts, diag


def parse_twelve_regular(payload,symbol,asset_class,trade_date,start_et,end_et):
    if payload.get("status") == "error":
        raise RuntimeError(str(payload.get("message") or "Twelve Data error"))
    start, end = _window_bounds(trade_date, start_et, end_et)
    facts: list[dict[str, Any]] = []
    parseable = 0
    date_match = 0
    window_rows = 0
    missing_volume_rows = 0
    invalid_volume_rows = 0
    for row in payload.get("values") or []:
        if not isinstance(row, dict):
            continue
        raw_dt = str(row.get("datetime") or "")
        try:
            ts = datetime.strptime(raw_dt, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
        except ValueError:
            continue
        parseable += 1
        if ts.date().isoformat() != trade_date:
            continue
        date_match += 1
        if not (start <= ts < end):
            continue
        window_rows += 1
        close = _number(row.get("close"))
        if close is None:
            continue
        optional_fields = ("open", "high", "low")
        parsed_optional = {field: _number(row.get(field)) for field in optional_fields}
        # Preserve the whole-row rejection for invalid numeric source values.
        volume, volume_status = _regular_source_volume(row.get("volume"))
        if volume_status == "malformed":
            invalid_volume_rows += 1
            continue
        if any(
            row.get(field) not in (None, "", "N/A") and parsed_optional[field] is None
            for field in optional_fields
        ):
            continue
        if volume_status == "missing":
            missing_volume_rows += 1
        elif volume_status == "invalid":
            invalid_volume_rows += 1
        fact: dict[str, Any] = {
            "symbol": symbol,
            "asset_class": asset_class,
            "session": "regular",
            "event_time": ts.isoformat(),
            "source_timestamp": ts.isoformat(),
            "open": parsed_optional["open"],
            "high": parsed_optional["high"],
            "low": parsed_optional["low"],
            "close": close,
            "volume": volume,
            "source_contract": "twelve_data_basic_regular_1min_v1",
        }
        facts.append({k: v for k, v in fact.items() if v is not None})
    facts.sort(key=lambda x: x["event_time"])
    return facts, {
        "provider": TWELVE,
        "raw_row_count": len(payload.get("values") or []),
        "timestamp_parseable_count": parseable,
        "trade_date_match_count": date_match,
        "window_row_count": window_rows,
        "missing_volume_row_count": missing_volume_rows,
        "invalid_volume_row_count": invalid_volume_rows,
        "target_window_match_count": len(facts),
        "feed_scope": "twelve_data_basic_us_equities_limited_realtime_coverage",
    }


def _close_state_path(store_root: Path, trade_date: str) -> Path:
    return store_root / "collector-state" / trade_date[:7] / f"{trade_date}-close-missing.json"


def _write_close_state(store_root: Path, trade_date: str, mode: str, missing: Sequence[str]) -> None:
    path = _close_state_path(store_root, trade_date)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "trade_date": trade_date,
        "updated_at": datetime.now(ET).isoformat(),
        "last_mode": mode,
        "missing": sorted(set(str(s) for s in missing)),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


def _read_close_state(store_root: Path, trade_date: str) -> list[str] | None:
    path = _close_state_path(store_root, trade_date)
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("trade_date") != trade_date or not isinstance(value.get("missing"), list):
        raise RuntimeError(f"invalid close missing state: {path}")
    return [str(s) for s in value["missing"]]


def _actual_cutoff(store_root: Path, refs: Sequence[Mapping[str, Any]]) -> str | None:
    return base._actual_cutoff_from_refs(store_root, list(refs))


def _decorate_context_facts(universe: Mapping[str, Any], facts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [collection.decorate_fact(universe, fact) for fact in facts]


def _minute_grid(trade_date: str, start_et: str, end_et: str) -> set[str]:
    start, end = _window_bounds(trade_date, start_et, end_et)
    if end <= start:
        raise CoverageContractError(f"invalid target window: {start_et}-{end_et}")
    expected: set[str] = set()
    current = start
    while current < end:
        expected.add(current.isoformat())
        current += timedelta(minutes=1)
    return expected


def _fact_timestamp(
    fact: Mapping[str, Any], trade_date: str, start_et: str, end_et: str
) -> datetime | None:
    raw = fact.get("event_time") or fact.get("source_timestamp")
    if not isinstance(raw, str):
        return None
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        timestamp = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        return None
    timestamp = timestamp.astimezone(ET)
    start, end = _window_bounds(trade_date, start_et, end_et)
    if timestamp.date().isoformat() != trade_date or not (start <= timestamp < end):
        return None
    return timestamp


def _full_window_from_one_provider(
    facts: Sequence[Mapping[str, Any]], trade_date: str, start_et: str, end_et: str
) -> bool:
    """Match the existing strict one-minute grid AND exact terminal fact.

    Selection uses a complete *single* provider window, never minute-level
    splicing, forward filling or a stale observation re-labeled as terminal.
    """
    if any(not _finite_regular_fact(fact) for fact in facts):
        return False
    expected = _minute_grid(trade_date, start_et, end_et)
    timestamps = [_fact_timestamp(fact, trade_date, start_et, end_et) for fact in facts]
    if len(timestamps) != len(expected) or any(t is None for t in timestamps):
        return False
    minute_set = {t.replace(second=0, microsecond=0).isoformat() for t in timestamps if t}
    _, window_end = _window_bounds(trade_date, start_et, end_et)
    return minute_set == expected and window_end - timedelta(minutes=1) in timestamps


def _fact_minute(fact: Mapping[str, Any], trade_date: str, start_et: str, end_et: str) -> str | None:
    timestamp = _fact_timestamp(fact, trade_date, start_et, end_et)
    return timestamp.replace(second=0, microsecond=0).isoformat() if timestamp else None


def _reason_from_exception(exc: BaseException) -> str:
    detail = f"{type(exc).__name__}:{exc}".lower()
    if "rate" in detail or "429" in detail or "too many requests" in detail:
        return "rate_limited"
    if "budget" in detail or "credit" in detail or "quota" in detail:
        return "budget_exhausted"
    return "transport_error"


def _reason_from_diagnostic(diag: Mapping[str, Any]) -> str | None:
    if diag.get("target_window_match_count", 0) > 0:
        return "success"
    if diag.get("status") == "provider_metadata_rejected":
        return "qualification_rejected"
    if diag.get("status") == "secret_missing":
        return None
    if diag.get("window_row_count", 0) > 0:
        return "qualification_rejected"
    if diag.get("trade_date_match_count", 0) > 0:
        return "outside_window"
    if diag.get("raw_row_count", 0) == 0 or diag.get("timestamp_parseable_count", 0) == 0:
        return "no_rows"
    return "stale_rows"


def _scope_coverage(
    *,
    requested_symbols: Sequence[str],
    capture_refs: Sequence[Mapping[str, Any]],
    facts_by_symbol: Mapping[str, Sequence[Mapping[str, Any]]] | None,
    missing_hint: Sequence[str],
    trade_date: str | None,
    target_window: Mapping[str, Any] | None,
    legacy_available: int | None = None,
    reason_classes: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    requested = [str(symbol).upper() for symbol in requested_symbols]
    requested_set = set(requested)
    if len(requested) != len(requested_set):
        raise CoverageContractError("requested symbols must be unique")
    hinted_missing = {str(symbol).upper() for symbol in missing_hint}
    if not hinted_missing <= requested_set:
        raise CoverageContractError("missing symbols must be requested symbols")

    # The old unit contract passed opaque refs without a target window. Keep
    # that compatibility surface, while every production call supplies facts
    # and the canonical one-minute window below.
    legacy = target_window is None and facts_by_symbol is None
    if legacy:
        missing = sorted(hinted_missing)
        qualified_count = min(
            legacy_available if legacy_available is not None else len(capture_refs),
            len(requested),
        )
        full_count = qualified_count if not missing else 0
        terminal_count = qualified_count if not missing else 0
        partial: list[str] = []
        available = qualified_count
    else:
        if not trade_date or not isinstance(target_window, Mapping):
            raise CoverageContractError("target window and trade date are required for semantic coverage")
        start_et = str(target_window.get("start") or "")
        end_et = str(target_window.get("end") or "")
        expected = _minute_grid(trade_date, start_et, end_et)
        window_start, window_end = _window_bounds(trade_date, start_et, end_et)
        facts_map = {str(symbol).upper(): list(facts) for symbol, facts in (facts_by_symbol or {}).items()}
        if not set(facts_map) <= requested_set:
            raise CoverageContractError("facts contain symbols outside requested scope")
        qualified_timestamps: dict[str, list[datetime]] = {}
        for symbol in requested:
            timestamps = [
                _fact_timestamp(fact, trade_date, start_et, end_et)
                for fact in facts_map.get(symbol, [])
            ]
            in_window = [timestamp for timestamp in timestamps if timestamp is not None]
            if in_window:
                qualified_timestamps[symbol] = in_window
        qualified = set(qualified_timestamps)
        missing_set = requested_set - qualified
        if missing_set != hinted_missing:
            raise CoverageContractError(
                f"missing symbols disagree with qualified facts: {sorted(hinted_missing)} != {sorted(missing_set)}"
            )
        full: set[str] = set()
        terminal: set[str] = set()
        for symbol in qualified:
            timestamps = qualified_timestamps[symbol]
            minutes = [timestamp.replace(second=0, microsecond=0).isoformat() for timestamp in timestamps]
            valid_minutes = [minute for minute in minutes if minute is not None]
            minute_set = set(valid_minutes)
            # Full-window means every expected one-minute interval in [start,
            # end) has exactly one qualified observation. Terminality is the
            # separate exact final-interval-boundary observation.
            is_full = len(valid_minutes) == len(expected) and minute_set == expected
            terminal_start = max(window_start, window_end - timedelta(minutes=1))
            has_terminal = terminal_start in set(timestamps)
            if is_full:
                full.add(symbol)
            if has_terminal:
                terminal.add(symbol)
        # A full-window symbol without the required terminal observation is
        # partial too; full and terminal counts remain distinct.
        partial = sorted(qualified - (full & terminal))
        qualified_count = len(qualified)
        full_count = len(full)
        terminal_count = len(terminal)
        missing = sorted(missing_set)
        available = qualified_count

    if not (full_count <= qualified_count <= len(requested)):
        raise CoverageContractError("full-window/qualified/requested coverage inequality failed")
    if terminal_count > qualified_count:
        raise CoverageContractError("terminal-observation/qualified coverage inequality failed")
    if set(missing) & set(partial):
        raise CoverageContractError("symbol cannot be both missing and partial")
    if len(missing) + qualified_count > len(requested):
        raise CoverageContractError("missing plus qualified coverage inequality failed")
    reason_payload = {
        str(symbol).upper(): sorted(set(classes))
        for symbol, classes in (reason_classes or {}).items()
    }
    if not set(reason_payload) <= requested_set:
        raise CoverageContractError("reason classes contain symbols outside requested scope")
    complete = (
        not missing
        and not partial
        and qualified_count == len(requested)
        and full_count == len(requested)
        and terminal_count == len(requested)
    )
    return {
        "requested_symbol_count": len(requested),
        "capture_object_count": len(capture_refs),
        "qualified_symbol_count": qualified_count,
        "full_window_symbol_count": full_count,
        "terminal_observation_symbol_count": terminal_count,
        "missing_symbols": missing,
        "partial_symbols": partial,
        "symbols_requested": len(requested),
        "symbols_available": available,
        "symbols_missing": len(missing),
        "complete": complete,
        "reason_classes": reason_payload,
    }


def _capture_facts(store_root: Path, refs: Sequence[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    facts_by_symbol: dict[str, list[dict[str, Any]]] = {}
    for ref in refs:
        doc = base._verify_local_blob(store_root, str(ref["path"]), str(ref["blob_sha"]))
        for fact in doc.get("qualified_facts") or []:
            if not isinstance(fact, Mapping) or not fact.get("symbol"):
                raise CoverageContractError("qualified capture fact requires symbol")
            symbol = str(fact["symbol"]).upper()
            facts_by_symbol.setdefault(symbol, []).append(dict(fact))
    return facts_by_symbol


def _maintenance_close_prior(
    store_root: Path, trade_date: str, start_et: str, end_et: str
) -> tuple[list[dict[str, Any]], list[str], dict[str, list[dict[str, Any]]]]:
    latest_path = store_root / "snapshots" / trade_date[:7] / trade_date / "close" / "latest.json"
    try:
        latest = json.loads(latest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], [], {}
    snapshot = base._verify_local_blob(store_root, latest["snapshot_path"], latest["snapshot_blob_sha"])
    if (snapshot.get("stage") != "close" or snapshot.get("trade_date") != trade_date
            or snapshot.get("target_window") != {"start": start_et, "end": end_et}):
        raise CoverageContractError("prior Close snapshot window disagrees with reviewed repair window")

    # Normal Close carries cumulative Open refs. Keep those exact refs, but
    # never let an old full-day Close masquerade as early-close evidence.
    windows = {
        "09:30-09:45": ("09:30", "09:45"),
        "09:45-10:00": ("09:45", "10:00"),
        "10:00-10:30": ("10:00", "10:30"),
        f"{start_et}-{end_et}": (start_et, end_et),
    }
    refs = list(snapshot["data_refs"])
    inherited: dict[str, list[dict[str, Any]]] = {}
    for ref in refs:
        capture = base._verify_local_blob(store_root, ref["path"], ref["blob_sha"])
        window = windows.get(ref.get("window"))
        if (window is None or capture.get("window") != dict(zip(("start", "end"), window))
                or capture.get("trade_date") != trade_date or capture.get("session") != "regular"
                or ref.get("provider") not in {NASDAQ, TWELVE}
                or capture.get("provider") != ref.get("provider")
                or _fact_timestamp({"event_time": capture.get("actual_data_cutoff")}, trade_date, *window) is None):
            raise CoverageContractError("prior Close capture window disagrees with reviewed repair window")
        facts = capture["qualified_facts"]
        if not isinstance(facts, list) or not facts:
            raise CoverageContractError("prior Close capture lacks qualified facts")
        for fact in facts:
            if (not isinstance(fact, Mapping) or not fact.get("symbol")
                    or str(fact["symbol"]).upper() != ref.get("symbol")
                    or fact.get("session") != "regular"):
                raise CoverageContractError("prior Close capture fact is outside its admitted scope")
            event = _fact_timestamp({"event_time": fact.get("event_time")}, trade_date, *window)
            source = _fact_timestamp({"event_time": fact.get("source_timestamp")}, trade_date, *window)
            if event is None or source != event:
                raise CoverageContractError("prior Close capture fact timestamp disagrees with its source")
            inherited.setdefault(ref["symbol"], []).append(dict(fact))
    return refs, list(snapshot["missing"]), inherited


def _readiness_observability(
    *,
    trade_date: str,
    end_et: str,
    collection_started_at: str,
    collection_completed_at: str,
    snapshot_generated_at: str | None = None,
    snapshot_ready_at: str | None = None,
) -> dict[str, Any]:
    _, target_end = _window_bounds(trade_date, end_et, end_et)
    started = datetime.fromisoformat(collection_started_at)
    completed = datetime.fromisoformat(collection_completed_at)
    generated = datetime.fromisoformat(snapshot_generated_at) if snapshot_generated_at else None
    ready = datetime.fromisoformat(snapshot_ready_at) if snapshot_ready_at else None
    if generated and completed > generated:
        raise CoverageContractError("snapshot generation precedes collection completion")
    if ready and generated and generated > ready:
        raise CoverageContractError("snapshot ready precedes snapshot generation")
    return {
        "semantics": "collector_observed_after_prewarm_not_github_queue_or_remote_store_commit_ready",
        "target_window_end": target_end.isoformat(),
        "collection_started_at": collection_started_at,
        "collection_completed_at": collection_completed_at,
        "collection_started_after_target_seconds": round((started - target_end).total_seconds(), 3),
        "collection_completed_after_target_seconds": round((completed - target_end).total_seconds(), 3),
        "snapshot_generated_at": snapshot_generated_at,
        "snapshot_ready_at": snapshot_ready_at,
        "window_end_to_snapshot_ready_seconds": (
            round((ready - target_end).total_seconds(), 3) if ready else None
        ),
    }


def _coverage_observability(
    *,
    full_universe: Sequence[tuple[str, str]],
    increment_universe: Sequence[tuple[str, str]],
    capture_refs: Sequence[Mapping[str, Any]],
    missing: Sequence[str],
    snapshot_missing: Sequence[str],
    prior_refs: Sequence[Mapping[str, Any]],
    provider_counts: Mapping[str, int],
    readiness: Mapping[str, Any],
    trade_date: str | None = None,
    target_window: Mapping[str, Any] | None = None,
    increment_window: Mapping[str, Any] | None = None,
    increment_facts_by_symbol: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    stage_facts_by_symbol: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    reason_classes: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    increment_missing = sorted(set(str(symbol) for symbol in missing))
    cumulative_missing = sorted(set(str(symbol) for symbol in snapshot_missing))
    required_count = len(full_universe)
    increment_scope = _scope_coverage(
        requested_symbols=[symbol for symbol, _asset in increment_universe],
        capture_refs=capture_refs,
        facts_by_symbol=increment_facts_by_symbol,
        missing_hint=increment_missing,
        trade_date=trade_date,
        target_window=increment_window or target_window,
        legacy_available=len(capture_refs),
        reason_classes=reason_classes,
    )
    stage_scope = _scope_coverage(
        requested_symbols=[symbol for symbol, _asset in full_universe],
        capture_refs=list(prior_refs) + list(capture_refs),
        facts_by_symbol=(
            stage_facts_by_symbol
            if stage_facts_by_symbol is not None
            else increment_facts_by_symbol
        ),
        missing_hint=cumulative_missing,
        trade_date=trade_date,
        target_window=target_window,
        legacy_available=len(prior_refs) + len(capture_refs),
        reason_classes=reason_classes,
    )
    return {
        "symbols_requested_in_increment": len(increment_universe),
        "symbols_available_in_increment": len(capture_refs),
        "symbols_missing_in_increment": len(increment_missing),
        "inherited_ref_count": len(prior_refs),
        "total_ref_count": len(prior_refs) + len(capture_refs),
        "provider_counts": dict(provider_counts),
        # Retain one canonical reason per symbol/class in the persisted snapshot.
        # Raw per-provider attempts remain available in diagnostic results.
        "reason_classes": {
            str(symbol).upper(): sorted(set(classes))
            for symbol, classes in (reason_classes or {}).items()
        },
        "increment": dict(increment_scope),
        "stage_snapshot": {
            **stage_scope,
            "symbols_required": required_count,
        },
        "readiness": dict(readiness),
    }


def _write_regular_capture(store_root,trade_date,mode,symbol,provider,facts,collection_started_at,start_et,end_et,durable_owner=None,source_listing=None):
    feed_scope = (
        "nasdaq_public_chart_last_sale_volume_v1"
        if provider == NASDAQ
        else "twelve_data_basic_us_equities_limited_realtime_coverage"
    )
    capture_id=f"{mode}-{symbol.lower()}-{datetime.now(ET).strftime('%H%M%S-et')}"
    if durable_owner is not None:
        window=f'{start_et}-{end_et}'.replace(':','')
        relative=f'data/market-data/sessions/{trade_date[:7]}/{trade_date}/regular/{window}/{provider}/{capture_id}.json'
        durable_owner.allowed.add(relative)
        durable_owner.safe_path(relative) # Validate parents/target before writer touches bytes.
    rel, blob = write_capture(
        store_root,
        trade_date=trade_date,
        session="regular",
        provider=provider,
        capture_id=capture_id,
        generated_at=collection_started_at,
        actual_data_cutoff=facts[-1]["source_timestamp"],
        window={"start": start_et, "end": end_et},
        feed_scope=feed_scope,
        qualified_facts=facts,
        missing_symbols=[],
        **({"source_listing": source_listing} if source_listing is not None else {}),
    )
    return rel,blob


class CloseTransportHeld(RuntimeError):
    """Event-owned request was held before transport."""


class CloseRetryProviderPermitDenied(RuntimeError):
    """A hosted retry refused before any provider was called."""


def collect_regular_window(
    *,
    mode: str,
    stage: str | None,
    trade_date: str,
    start_et: str,
    end_et: str,
    store_root: Path,
    universe_config: Mapping[str, Any],
    config: Mapping[str, Any],
    access: Mapping[str, Any],
    symbols_override: Sequence[str] | None = None,
    eligible_universe: Sequence[tuple[str, str]] | None = None,
    durable_owner=None,
    close_retry_permit=None,
    close_symbol_permit=None,
    close_transport_current=None,
) -> dict[str, Any]:
    full_universe = list(eligible_universe) if eligible_universe is not None else collection.intraday_universe(universe_config)
    if mode == HISTORICAL_CONTEXT_REPAIR and eligible_universe is None:
        # Sector ETFs are a separate canonical group, not regular intraday
        # requests. Admit them to cumulative Close scope without fetching the
        # full scope: the maintenance caller still supplies symbols_override.
        full_universe = sorted({
            **dict(full_universe),
            **dict(collection.close_supported_baseline_universe(universe_config)),
        }.items())
    by_symbol = dict(full_universe)
    if symbols_override is None:
        universe = full_universe
    else:
        requested = [str(symbol).upper() for symbol in symbols_override]
        unknown = sorted(set(requested) - set(by_symbol))
        if unknown:
            raise RuntimeError(f"symbols_override outside eligible collection universe: {unknown}")
        universe = [(symbol, by_symbol[symbol]) for symbol in requested]

    maintenance_prior = (
        _maintenance_close_prior(store_root, trade_date, start_et, end_et)
        if stage == "close" and mode == HISTORICAL_CONTEXT_REPAIR else None
    )
    if durable_owner is not None:durable_owner.begin_intraday(trade_date,stage or mode,start_et,end_et)
    collection_started_at = datetime.now(ET).isoformat()
    durable_captures={}
    close_listings={}

    facts_by_symbol: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    diagnostics: dict[str, list[dict[str, Any]]] = {}
    failures: dict[str, list[str]] = {}
    reason_classes: dict[str, list[str]] = {}
    unmapped_reason_details: dict[str, list[str]] = {}

    def record_reason(symbol: str, reason: str | None, detail: str) -> None:
        if reason is None:
            unmapped_reason_details.setdefault(symbol, []).append(detail[:240])
            return
        if reason not in NORMALIZED_REASON_CLASSES:
            raise CoverageContractError(f"unknown normalized reason class: {reason}")
        reason_classes.setdefault(symbol, []).append(reason)

    symbol_decisions = {}
    if close_symbol_permit is not None and (
        mode not in {"close", "close_retry", "close_final"} or stage != "close" or not universe
        or close_retry_permit is not None
    ):
        raise CloseRetryProviderPermitDenied("invalid symbol-scoped Close retry")

    def exact_transport():
        return close_transport_current(trade_date=trade_date, start_et=start_et, end_et=end_et)

    def nasdaq_job(symbol: str, asset: str):
        if close_symbol_permit is not None:
            try:
                decision = close_symbol_permit(mode=mode, trade_date=trade_date, target_symbols=(symbol,))
            except Exception:
                decision = "unverified"
            symbol_decisions[symbol] = decision
            if decision != "reserved":
                return None
        return symbol, fetch_nasdaq_regular(
            symbol, asset, trade_date, start_et, end_et, access,
            **({"transport_guard": exact_transport} if close_transport_current is not None else {}),
        )

    workers = max(1, int(access["nasdaq_public_intraday"].get("max_workers") or 4))
    if close_retry_permit is not None:
        if mode not in {"close_retry", "close_final"} or stage != "close" or not universe:
            raise CloseRetryProviderPermitDenied("invalid guarded Close retry scope")
        try:
            decision = close_retry_permit(
                mode=mode, trade_date=trade_date,
                target_symbols=tuple(sorted(symbol for symbol, _ in universe)),
            )
        except Exception:
            raise CloseRetryProviderPermitDenied("unverified pre-provider Close permit") from None
        if decision != "reserved":
            raise CloseRetryProviderPermitDenied("no fresh pre-provider Close permit")
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(universe)))) as pool:
        futures = {pool.submit(nasdaq_job, symbol, asset): symbol for symbol, asset in universe}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                observed = future.result()
                if observed is None and close_symbol_permit is not None:
                    continue
                _symbol, (facts, diag) = observed
                facts = [fact for fact in facts if _finite_regular_fact(fact)]
                reason = "success" if facts else _reason_from_diagnostic(diag)
                diag = dict(diag)
                diag["reason_class"] = reason
                diagnostics.setdefault(symbol, []).append(diag)
                record_reason(symbol, reason, f"{NASDAQ}:{diag}")
                if facts:
                    facts_by_symbol[symbol] = (NASDAQ, _decorate_context_facts(universe_config, facts))
                else:
                    failures.setdefault(symbol, []).append("nasdaq_no_qualified_target_window_facts")
            except Exception as exc:  # noqa: BLE001
                failures.setdefault(symbol, []).append(f"nasdaq:{type(exc).__name__}:{exc}")
                record_reason(symbol, _reason_from_exception(exc), f"{NASDAQ}:{type(exc).__name__}:{exc}")

    # The primary endpoint may emit only a sparse trade chart even when every
    # returned row is truthful. Try a whole-provider fallback only when the
    # explicit access contract permits it and the primary is not full-window.
    # Close retries are deliberately missing-only recovery operations, not
    # another full-window source-election pass over a sparse-but-valid hint.
    try_sparse_fallback = (
        mode not in ("close_retry", "close_final", HISTORICAL_CONTEXT_REPAIR)
        and bool(
            access.get("regular_intraday_collection", {}).get(
                "fallback_when_primary_is_incomplete_target_window", False
            )
        )
    )
    for symbol, asset in universe:
        if close_symbol_permit is not None and symbol_decisions.get(symbol) != "reserved":
            continue
        primary = facts_by_symbol.get(symbol)
        if primary is not None and (
            not try_sparse_fallback
            or _full_window_from_one_provider(primary[1], trade_date, start_et, end_et)
        ):
            continue
        rejection=None
        try:
            if durable_owner is not None:
                from dynamic_intraday_response import fetch_guarded
                fetch=lambda *args,**kwargs:fetch_guarded(*args,**kwargs,writer=durable_owner)
            else:fetch=fetch_twelve_regular
            capture_listing=(durable_owner is None and mode == "close" and stage == "close"
                             and trade_date == collection_started_at[:10] and symbol in REVIEWED_TWELVE_CLOSE_LISTINGS)
            facts, diag = fetch(
                symbol,
                asset,
                trade_date,
                start_et,
                end_et,
                store_root=store_root,
                config=config,
                access=access,
                **({"capture_listing": True} if capture_listing else {}),
                **({"transport_guard": exact_transport} if close_transport_current is not None else {}),
            )
            facts = [fact for fact in facts if _finite_regular_fact(fact)]
            reason = "success" if facts else _reason_from_diagnostic(diag)
            diag = dict(diag)
            wire_listing = diag.pop("_wire_source_listing", None)
            diag["reason_class"] = reason
            diagnostics.setdefault(symbol, []).append(diag)
            record_reason(symbol, reason, f"{TWELVE}:{diag}")
            if facts:
                # With a nonempty primary, replace the *entire* symbol/window
                # only if the alternate is complete; otherwise preserve the
                # qualified primary without a cross-provider minute splice.
                if primary is None or _full_window_from_one_provider(
                    facts, trade_date, start_et, end_et
                ):
                    facts_by_symbol[symbol] = (TWELVE, _decorate_context_facts(universe_config, facts))
                    if (wire_listing is not None and capture_listing and diag.get("provider") == TWELVE
                            and diag.get("feed_scope") == TWELVE_REGULAR_FEED):
                        close_listings[symbol] = wire_listing
                else:
                    diag["fallback_not_selected"] = "alternate_window_incomplete"
            else:
                failures.setdefault(symbol, []).append("twelve_no_qualified_target_window_facts")
        except Exception as exc:  # noqa: BLE001
            if durable_owner is not None:
                from dynamic_daily_owner import DynamicPublicationUnknown
                from dynamic_intraday_response import KnownIntradayRejection
                if not isinstance(exc,KnownIntradayRejection):durable_owner.abort()
                rejection=exc
            failures.setdefault(symbol, []).append(f"twelve:{type(exc).__name__}:{exc}")
            record_reason(symbol, _reason_from_exception(exc), f"{TWELVE}:{type(exc).__name__}:{exc}")
        if durable_owner is not None and durable_owner.active is not None:
            try:
                selected=facts_by_symbol.get(symbol)
                ref=None
                if selected:
                    provider,chosen=selected
                    ref=_write_regular_capture(store_root,trade_date,mode,symbol,provider,chosen,collection_started_at,start_et,end_et,durable_owner=durable_owner)
                    durable_captures[symbol]=ref
                durable_owner.close_intraday(ref[0] if ref else None,'REJECTED' if rejection else ('SELECTED_TWELVE' if selected and selected[0]==TWELVE else 'UNSELECTED_VALID'))
            except Exception:durable_owner.abort()
        if rejection is not None:raise rejection

    context_specs = collection.context_by_symbol(universe_config)
    sector_symbols = set(collection.sector_symbols(universe_config))
    capture_refs: list[dict[str, Any]] = []
    missing: list[str] = []
    provider_counts: dict[str, int] = {}
    successful: set[str] = set()
    for symbol, _asset in universe:
        selected = facts_by_symbol.get(symbol)
        if selected is None:
            missing.append(symbol)
            continue
        successful.add(symbol)
        provider, facts = selected
        provider_counts[provider] = provider_counts.get(provider, 0) + 1
        if symbol in durable_captures:
            rel,blob=durable_captures[symbol]
        else:
            rel,blob=_write_regular_capture(store_root,trade_date,mode,symbol,provider,facts,collection_started_at,start_et,end_et,
                source_listing=close_listings.get(symbol) if provider == TWELVE else None)
        if symbol in context_specs:
            kind = "cross_asset_proxy_capture"
        elif symbol in sector_symbols:
            kind = "sector_context_capture"
        else:
            kind = "regular_intraday_capture"
        capture_refs.append(
            {
                "path": rel,
                "blob_sha": blob,
                "kind": kind,
                "window": f"{start_et}-{end_et}",
                "provider": provider,
                "symbol": symbol,
                "reason_class": "success",
            }
        )

    stage_name = stage or mode
    if stage_name == "open_30m":
        prior_stage = "open_15m"
    elif stage_name == "open_60m":
        prior_stage = "open_30m"
    elif stage_name == "close" and mode == "close":
        prior_stage = "open_60m"
    elif stage_name == "close" and mode in ("close_retry", "close_final", HISTORICAL_CONTEXT_REPAIR):
        prior_stage = "close"
    else:
        prior_stage = None

    prior_refs: list[dict[str, Any]] = []
    prior_missing: list[str] = []
    if maintenance_prior is not None:
        prior_refs, prior_missing, prior_facts = maintenance_prior
    elif prior_stage:
        prior_refs, prior_missing = base._load_prior_snapshot(store_root, trade_date, prior_stage)
        if stage_name in ("open_30m", "open_60m") and not prior_refs and not prior_missing:
            prior_missing = [symbol for symbol, _asset in full_universe]

    increment_facts = {
        symbol: facts for symbol, (_provider, facts) in facts_by_symbol.items()
    }
    if maintenance_prior is None:
        prior_facts = _capture_facts(store_root, prior_refs) if prior_refs else {}
    stage_facts = {symbol: list(facts) for symbol, facts in prior_facts.items()}
    for symbol, facts in increment_facts.items():
        stage_facts.setdefault(symbol, []).extend(facts)

    if stage_name in ("open_30m", "open_60m"):
        requested_stage_symbols = {symbol for symbol, _asset in full_universe}
        prior_missing_set = {str(symbol).upper() for symbol in prior_missing}
        if not prior_missing_set <= requested_stage_symbols:
            raise CoverageContractError("prior snapshot missing symbols must be requested symbols")
        prior_qualified_symbols = {
            symbol for symbol in requested_stage_symbols if prior_facts.get(symbol)
        }
        if prior_missing_set & prior_qualified_symbols:
            raise CoverageContractError("prior snapshot cannot mark a qualified symbol missing")
        stage_qualified_symbols = {
            symbol for symbol in requested_stage_symbols if stage_facts.get(symbol)
        }
        snapshot_missing = sorted(requested_stage_symbols - stage_qualified_symbols)
    elif stage_name == "close" and mode == HISTORICAL_CONTEXT_REPAIR:
        # Maintenance is a restricted increment, not a replacement Close
        # universe. Missing is based on the union of qualified window facts;
        # an unsuccessful refresh must not erase a valid inherited capture.
        requested_stage_symbols = {symbol for symbol, _asset in full_universe}
        prior_missing_set = {str(symbol).upper() for symbol in prior_missing}
        if not prior_missing_set <= requested_stage_symbols:
            raise CoverageContractError("prior snapshot missing symbols must be requested symbols")
        prior_qualified_symbols = {
            symbol for symbol, facts in prior_facts.items()
            if any(_fact_timestamp(fact, trade_date, start_et, end_et) is not None for fact in facts)
        }
        if prior_missing_set & prior_qualified_symbols:
            raise CoverageContractError("prior snapshot cannot mark a qualified symbol missing")
        stage_qualified_symbols = {
            symbol for symbol, facts in stage_facts.items()
            if any(_fact_timestamp(fact, trade_date, start_et, end_et) is not None for fact in facts)
        }
        snapshot_missing = sorted(requested_stage_symbols - stage_qualified_symbols)
    elif stage_name == "close" and mode in ("close_retry", "close_final"):
        # Match selector/coverage symbol identity before subtracting successes.
        prior_missing_set = {str(symbol).upper() for symbol in prior_missing}
        snapshot_missing = sorted((prior_missing_set - successful) | set(missing))
    else:
        snapshot_missing = sorted(set(missing))

    if stage_name == "close" and mode in ("close", "close_retry", "close_final") and (
        close_symbol_permit is None or capture_refs
    ):
        _write_close_state(store_root, trade_date, mode, snapshot_missing)

    collection_completed_at = datetime.now(ET).isoformat()
    target_start = "09:30" if stage_name.startswith("open_") else start_et
    increment_window = {"start": start_et, "end": end_et}
    stage_window = {"start": target_start, "end": end_et}
    readiness = _readiness_observability(
        trade_date=trade_date,
        end_et=end_et,
        collection_started_at=collection_started_at,
        collection_completed_at=collection_completed_at,
    )
    coverage = _coverage_observability(
        full_universe=full_universe,
        increment_universe=universe,
        capture_refs=capture_refs,
        missing=missing,
        snapshot_missing=snapshot_missing,
        prior_refs=prior_refs,
        provider_counts=provider_counts,
        readiness=readiness,
        trade_date=trade_date,
        target_window=stage_window,
        increment_window=increment_window,
        increment_facts_by_symbol=increment_facts,
        stage_facts_by_symbol=stage_facts,
        reason_classes=reason_classes,
    )
    coverage["unmapped_reason_details"] = dict(unmapped_reason_details)

    symbol_summary = {}
    if close_symbol_permit is not None:
        symbol_summary = {
            "close_symbol_fenced_skip_count": sum(d == "existing" for d in symbol_decisions.values()),
            "close_symbol_unknown_count": sum(d not in ("reserved", "existing", "not_authorized")
                                              for d in symbol_decisions.values()),
            "close_symbol_not_authorized_count": sum(d == "not_authorized" for d in symbol_decisions.values()),
            "close_symbol_granted_count": sum(d == "reserved" for d in symbol_decisions.values()),
        }
    if not capture_refs:
        return {
            **symbol_summary,
            "mode": mode,
            "status": (
                ("close_symbol_permit_unverified" if symbol_summary["close_symbol_unknown_count"]
                 or symbol_summary["close_symbol_not_authorized_count"] else "close_symbols_already_fenced")
                if symbol_summary and not symbol_summary["close_symbol_granted_count"] else "no_new_qualified_facts"
            ),
            "symbols_requested_in_increment": len(universe),
            "symbols_missing_in_increment": len(missing),
            "missing": missing,
            "snapshot_missing": snapshot_missing,
            "provider_counts": provider_counts,
            "failures": failures,
            "diagnostics": diagnostics,
            "reason_classes": reason_classes,
            "coverage": coverage,
            "collection_timing": readiness,
            "snapshot_written": False,
        }

    all_refs = prior_refs + capture_refs
    sid = f"{mode}-{datetime.now(ET).strftime('%H%M%S-et')}"
    snapshot_generated_at = datetime.now(ET).isoformat()
    readiness = _readiness_observability(
        trade_date=trade_date,
        end_et=end_et,
        collection_started_at=collection_started_at,
        collection_completed_at=collection_completed_at,
        snapshot_generated_at=snapshot_generated_at,
    )
    coverage["readiness"] = readiness
    snapshot_path, _latest_changed = write_snapshot(
        store_root,
        stage=stage_name,
        trade_date=trade_date,
        snapshot_id=sid,
        generated_at=snapshot_generated_at,
        data_refs=all_refs,
        coverage=coverage,
        missing=snapshot_missing,
        target_window={"start": target_start, "end": end_et},
        actual_data_cutoff=_actual_cutoff(store_root, all_refs),
    )
    snapshot_ready_at = datetime.now(ET).isoformat()
    readiness = _readiness_observability(
        trade_date=trade_date,
        end_et=end_et,
        collection_started_at=collection_started_at,
        collection_completed_at=collection_completed_at,
        snapshot_generated_at=snapshot_generated_at,
        snapshot_ready_at=snapshot_ready_at,
    )
    coverage["readiness"] = readiness
    return {
        **symbol_summary,
        "mode": mode,
        "status": (
            "ok"
            if coverage["increment"]["complete"] and coverage["stage_snapshot"]["complete"]
            else "partial"
        ),
        "symbols_requested_in_increment": len(universe),
        "symbols_available_in_increment": len(capture_refs),
        "symbols_missing_in_increment": len(missing),
        "missing": missing,
        "snapshot_missing": snapshot_missing,
        "provider_counts": provider_counts,
        "failures": failures,
        "diagnostics": diagnostics,
        "reason_classes": reason_classes,
        "unmapped_reason_details": unmapped_reason_details,
        "coverage": coverage,
        "collection_timing": readiness,
        "refs": len(all_refs),
        "snapshot_path": snapshot_path,
        "snapshot_written": True,
        "context_categories_requested": sorted(
            {context_specs[symbol]["category"] for symbol, _asset in universe if symbol in context_specs}
        ),
        "sector_symbols_requested": sorted(symbol for symbol, _asset in universe if symbol in sector_symbols),
    }


def _retry_symbols(store_root: Path, trade_date: str, universe_config: Mapping[str, Any]) -> list[str]:
    state = _read_close_state(store_root, trade_date)
    if state is not None:
        return state
    refs, prior_missing = base._load_prior_snapshot(store_root, trade_date, "close")
    if refs or prior_missing:
        return prior_missing
    return [symbol for symbol, _asset in collection.intraday_universe(universe_config)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        required=True,
        choices=[
            "previous_session_eod",
            "premarket",
            "open_15m",
            "open_30m",
            "open_60m",
            "close",
            "close_retry",
            "close_final",
            HISTORICAL_CONTEXT_REPAIR,
        ],
    )
    parser.add_argument("--trade-date")
    parser.add_argument("--store-root", default="sources/market-data")
    parser.add_argument("--universe", default="config/collection-universe.json")
    parser.add_argument("--config", default="config/market-data-store.yaml")
    parser.add_argument("--access-config", default="config/market-data-collector-access.yaml")
    parser.add_argument("--maintenance-authorized", action="store_true")
    parser.add_argument("--scheduled-eod-target-guard", action="store_true")
    args = parser.parse_args(argv)
    if args.scheduled_eod_target_guard and args.mode != "previous_session_eod":
        parser.error("--scheduled-eod-target-guard requires previous_session_eod")

    trade_date = args.trade_date or datetime.now(ET).strftime("%Y-%m-%d")
    store_root = Path(args.store_root)
    universe_config = collection.load_collection_universe(args.universe)
    config = base.load_yaml(args.config)
    access = base.load_yaml(args.access_config)

    if args.mode == HISTORICAL_CONTEXT_REPAIR and not args.maintenance_authorized:
        raise RuntimeError("historical_context_repair requires --maintenance-authorized")

    if args.mode == "previous_session_eod":
        watchlist, completeness = collection.compatibility_views(universe_config)
        result = base.collect_previous_session_eod(
            trade_date=trade_date,
            store_root=store_root,
            watchlist=watchlist,
            completeness=completeness,
            config=config,
            access=access,
            scheduled_target_guard=args.scheduled_eod_target_guard,
        )
    elif args.mode == "open_15m":
        result = collect_regular_window(mode=args.mode, stage=None, trade_date=trade_date, start_et="09:30", end_et="09:45", store_root=store_root, universe_config=universe_config, config=config, access=access)
    elif args.mode == "open_30m":
        result = collect_regular_window(mode=args.mode, stage=None, trade_date=trade_date, start_et="09:45", end_et="10:00", store_root=store_root, universe_config=universe_config, config=config, access=access)
    elif args.mode == "open_60m":
        result = collect_regular_window(mode=args.mode, stage=None, trade_date=trade_date, start_et="10:00", end_et="10:30", store_root=store_root, universe_config=universe_config, config=config, access=access)
    elif args.mode in ("close", "close_retry", "close_final"):
        symbols_override = None
        if args.mode in ("close_retry", "close_final"):
            symbols_override = _retry_symbols(store_root, trade_date, universe_config)
            if not symbols_override:
                print(json.dumps({"mode": args.mode, "status": "nothing_missing", "changed": 0}, sort_keys=True))
                return 0
        result = collect_regular_window(mode=args.mode, stage="close", trade_date=trade_date, start_et="15:45", end_et="16:00", store_root=store_root, universe_config=universe_config, config=config, access=access, symbols_override=symbols_override)
        result["terminal_semantics"] = "timestamped_regular_session_context_provider_specific_not_official_close_or_sip"
    elif args.mode == HISTORICAL_CONTEXT_REPAIR:
        reviewed_close = scheduled_close(trade_date)
        if reviewed_close is None:
            raise RuntimeError("historical_context_repair requires a reviewed open exchange session")
        window = candidate_close_window(trade_date)
        if window["end"] != reviewed_close:
            raise RuntimeError("historical_context_repair close window disagrees with reviewed calendar")
        _, cutoff = _window_bounds(trade_date, window["start"], window["end"])
        if datetime.now(ET) < cutoff:
            raise RuntimeError("historical_context_repair reviewed close has not passed")
        maintenance_universe = collection.close_supported_baseline_universe(universe_config)
        result = collect_regular_window(
            mode=args.mode,
            stage="close",
            trade_date=trade_date,
            start_et=window["start"],
            end_et=window["end"],
            store_root=store_root,
            universe_config=universe_config,
            config=config,
            access=access,
            symbols_override=[symbol for symbol, _asset in maintenance_universe],
        )
        result["repair_scope"] = "cutoff_valid_close_supported_baseline"
        result["terminal_semantics"] = "timestamped_regular_session_supported_baseline_context_provider_specific_not_official_close_or_sip"
    else:
        result = {"mode": args.mode, "status": "no_qualified_live_premarket_adapter_registered", "changed": 0}

    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
