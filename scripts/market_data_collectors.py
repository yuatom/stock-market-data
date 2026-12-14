#!/usr/bin/env python3
"""Deterministic free-source market-data collectors.

This module is the implementation behind collect_market_data.py. It never owns
report research, decision, projection, or canonical report finalization.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import stat
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import yaml

try:
    from scripts.raw_response_evidence import decimal_json_float
except ModuleNotFoundError as exc:
    if exc.name != "scripts":
        raise
    from raw_response_evidence import decimal_json_float

try:
    from market_data_store import (
        GapRepairRollbackError,
        MarketDataConflict,
        canonical_bytes,
        append_daily_bars,
        repair_active_daily_gaps,
        quarantine_daily_volume,
        assert_legacy_basis,
        git_blob_sha_bytes,
        json_sha256,
        read_daily_series,
        read_affine_ordinary_daily_series,
        read_local_source_volume_packet,
        row_local_source_volume_dates,
        write_capture,
        write_snapshot,
    )
except ImportError:  # pragma: no cover
    from scripts.market_data_store import (
        GapRepairRollbackError,
        MarketDataConflict,
        canonical_bytes,
        append_daily_bars,
        repair_active_daily_gaps,
        quarantine_daily_volume,
        assert_legacy_basis,
        git_blob_sha_bytes,
        json_sha256,
        read_daily_series,
        read_affine_ordinary_daily_series,
        read_local_source_volume_packet,
        row_local_source_volume_dates,
        write_capture,
        write_snapshot,
    )

try:
    from scripts.eleven_symbol_append import classify_daily_overlap, compare_source_volume_overlap
except ModuleNotFoundError as exc:
    if exc.name != 'scripts': raise
    from eleven_symbol_append import classify_daily_overlap, compare_source_volume_overlap

try:
    from scripts.normal_daily_missing_repair import OHLC, fill_missing_regular_daily_fields, ordinary_input_price_state
    from scripts.reviewed_equity_calendar import missing_repair_sessions, previous_eligible_eod_session
except ModuleNotFoundError as exc:
    if exc.name != 'scripts': raise
    from normal_daily_missing_repair import OHLC, fill_missing_regular_daily_fields, ordinary_input_price_state
    from reviewed_equity_calendar import missing_repair_sessions, previous_eligible_eod_session

ET = ZoneInfo("America/New_York")
TWELVE_PROVIDER = "twelve_data_basic"
NASDAQ_PROVIDER = "nasdaq_public_intraday"
MAX_CONFLICT_DIAGNOSTIC_RECORDS = 32
_DAILY_BAR_FIELDS = ("open", "high", "low", "close", "volume", "source_timestamp")


class BudgetExceeded(RuntimeError):
    pass


class _TwelveRateLimited(RuntimeError):
    """Pinned Twelve endpoint refused more calls; not proof of daily exhaustion."""


class StoreIntegrityError(RuntimeError):
    pass


def load_yaml(path: str | Path) -> dict[str, Any]:
    value = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected mapping: {path}")
    return value


def load_json(path: str | Path) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected object: {path}")
    return value


class _NoCaptureRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return None


def _read_capture_chunked(response: Any, maximum_bytes: int) -> bytes:
    """Validate framing before returning entity bytes; stdlib decoding is lenient."""
    token = rb"[!#$%&'*+\-.^_`|~0-9A-Za-z]+"
    quoted = rb'"(?:[\t\x20\x21\x23-\x5b\x5d-\x7e\x80-\xff]|\\[\t\x20-\x7e\x80-\xff])*"'
    size_line = re.compile(rb"([0-9A-Fa-f]+)(?:[ \t]*;[ \t]*" + token +
                           rb"(?:[ \t]*=[ \t]*(?:" + token + rb"|" + quoted + rb"))?)*\r\n")
    trailer_line = re.compile(rb"(" + token + rb"):[\t\x20-\x7e\x80-\xff]*\r\n")
    stream = response.fp
    if response.chunked is not True or stream is None:
        raise RuntimeError("raw transport chunk decoder unavailable")
    framing_bytes = 0

    def incomplete():
        raise http.client.IncompleteRead(b"")

    def read_line():
        nonlocal framing_bytes
        line = stream.readline(8193)
        framing_bytes += len(line)
        if len(line) > 8192 or not line.endswith(b"\r\n") or framing_bytes > 65536:
            incomplete()
        return line

    def read_exact(size):
        chunks = []
        while size:
            part = stream.read(size)
            if not part:
                incomplete()
            chunks.append(part)
            size -= len(part)
        return b"".join(chunks)

    body = bytearray()
    while True:
        match = size_line.fullmatch(read_line())
        if match is None:
            incomplete()
        size = int(match[1], 16)
        if size == 0:
            while True:
                line = read_line()
                if line == b"\r\n":
                    return bytes(body)
                trailer = trailer_line.fullmatch(line)
                if trailer is None or trailer[1].lower() in (b"content-length", b"transfer-encoding"):
                    incomplete()
        if size > maximum_bytes - len(body):
            raise RuntimeError("raw response byte bound rejected")
        body.extend(read_exact(size))
        framing_bytes += 2
        if framing_bytes > 65536 or read_exact(2) != b"\r\n":
            incomplete()


def _http_raw(url: str, *, timeout: int, user_agent: str, maximum_bytes: int, before_request=None) -> bytes:
    """Bounded capture transport; never follow a redirect carrying credentials.

    Existing JSON transport is unchanged. Caller owns authorization, budget,
    global serialization, evidence destination and all market qualification.
    """
    if (type(maximum_bytes) is not int or not 0 < maximum_bytes <= 4 * 1024 * 1024 or
        type(timeout) is not int or not 0 < timeout <= 120 or
        not isinstance(user_agent, str) or not user_agent or len(user_agent) > 256 or
        any(ord(char) < 32 or ord(char) > 126 for char in user_agent)):
        raise RuntimeError("invalid raw transport bounds")
    request = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "application/json"})
    opener = urllib.request.build_opener(_NoCaptureRedirect())
    if before_request is not None:before_request()
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError("raw transport HTTP status rejected")
        media_types = response.headers.get_all("content-type", [])
        media_type = media_types[0].split(";", 1)[0].strip().lower() if len(media_types) == 1 else ""
        if not re.fullmatch(r"application/(?:json|[!#$%&'*+\-.^_`|~0-9a-z]+\+json)", media_type):
            raise RuntimeError("raw transport content type rejected")
        lengths = response.headers.get_all("content-length", [])
        encodings = response.headers.get_all("transfer-encoding", [])
        if (len(lengths) > 1 or len(encodings) > 1 or (lengths and encodings) or
            (encodings and encodings[0].lower() != "chunked")):
            raise RuntimeError("raw transport framing rejected")
        expected_length = None
        if lengths:
            value = lengths[0].strip()
            if not value.isascii() or not value.isdecimal() or len(value) > 10:
                raise RuntimeError("raw transport framing rejected")
            expected_length = int(value)
            if not 0 < expected_length <= maximum_bytes:
                raise RuntimeError("raw response byte bound rejected")
        raw = _read_capture_chunked(response, maximum_bytes) if encodings else response.read(maximum_bytes + 1)
        if expected_length is not None and len(raw) != expected_length:
            raise RuntimeError("raw transport incomplete body")
    if not raw or len(raw) > maximum_bytes:
        raise RuntimeError("raw response byte bound rejected")
    return raw


class _TrackJSONRedirect(urllib.request.HTTPRedirectHandler):
    """Observe, but do not change, the legacy JSON redirect policy."""
    seen = False

    def redirect_request(self, *args, **kwargs):
        self.seen = True
        return super().redirect_request(*args, **kwargs)


class _ExactUnambiguousJSON(dict):
    """In-process witness only, never constructed from a user JSON marker."""


class _JSONWithIdentityDuplicates(dict):
    """Temporary pair-hook result with only the repeated routing keys recorded."""

    def __init__(self, value, repeated):
        super().__init__(value)
        self.repeated = repeated


class _AmbiguousRegularIdentityJSON(dict):
    """In-process signal, not a key the response body can supply."""


def _quota_utc_now():
    return datetime.now(timezone.utc)


def _twelve_quota_headers(headers, started, received):
    """Optional direct-HTTPS observation, never a plan or consumption grant."""
    utc_minute = started.strftime("%Y-%m-%dT%H:%MZ")
    if (not timedelta(0) <= received - started <= timedelta(seconds=30)
            or received.strftime("%Y-%m-%dT%H:%MZ") != utc_minute):
        return None
    def unique(name):
        fields = headers.get_all(name, [])
        return fields[0] if len(fields) == 1 and type(fields[0]) is str else None
    try:
        values = [unique(name) for name in ("api-credits-used", "api-credits-left")]
        if any(v is None or not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})", v) for v in values):
            return None
        used, left = map(int, values)
        if not used or headers.get_all("Age", []) not in ([], ["0"]):
            return None
        raw_date = unique("Date")
        if raw_date is None or not re.fullmatch(
                r"[A-Z][a-z]{2}, [0-9]{2} [A-Z][a-z]{2} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT", raw_date):
            return None
        origin_time = parsedate_to_datetime(raw_date)
        # The provider resets credits at the minute boundary. A Date that
        # falls in an adjacent minute is not the same quota observation,
        # even when skew would otherwise be acceptable.
        if (origin_time.strftime("%Y-%m-%dT%H:%MZ") != utc_minute
                or not started - timedelta(seconds=5) <= origin_time <= received + timedelta(seconds=5)):
            return None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None
    return dict(status="observed_not_entitlement", provider=TWELVE_PROVIDER, used=used, left=left,
                accounting_et_date=started.astimezone(ET).date().isoformat(), utc_minute=utc_minute,
                request_started_at_utc=started.isoformat(), response_observed_at_utc=received.isoformat())


def _http_json(url: str, *, timeout: int, user_agent: str, decimal_floats=False,
               track_final_identity=False, observe_regular_identity=False,
               observe_twelve_quota=False, reject_redirects=False) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    redirect = _TrackJSONRedirect() if track_final_identity else None
    handler = _NoCaptureRedirect() if reject_redirects else redirect
    open_response = urllib.request.build_opener(handler).open if handler else urllib.request.urlopen
    duplicate = False

    def collect_pairs(pairs):
        nonlocal duplicate
        result = {}
        repeated = set()
        for key, value in pairs:
            if key in result:
                duplicate = True
                if observe_regular_identity and key in {"meta", "symbol", "interval"}:
                    repeated.add(key)
            result[key] = value
        return _JSONWithIdentityDuplicates(result, repeated) if repeated else result

    exact_endpoint = False
    quota = None
    # Exact pinned API literal; no raw URL, header or API key becomes durable evidence.
    quota_requested = observe_twelve_quota and redirect is not None and url.startswith(
        "https://api.twelvedata.com/time_series?")
    started = _quota_utc_now() if quota_requested else None
    try:
        opened = open_response(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if reject_redirects and 300 <= exc.code < 400:
            exc.close()
            raise RuntimeError("reviewed daily request redirect rejected") from None
        if quota_requested and exc.code == 429 and not redirect.seen and exc.geturl() == request.full_url:
            exc.close()
            raise _TwelveRateLimited("Twelve Data rate limited") from None
        raise
    with opened as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        content_type = response.headers.get("content-type", "")
        if "json" not in content_type.lower():
            raise RuntimeError(f"non-json response: {content_type}")
        if redirect is not None:
            # Compare the effective URL to the exact original in memory only;
            # a u-turn redirect back to it still lacks authority.
            try:
                exact_endpoint = not redirect.seen and response.geturl() == request.full_url
            except (AttributeError, ValueError, TypeError):
                pass
        if started is not None:
            received = _quota_utc_now()
            if exact_endpoint:
                quota = _twelve_quota_headers(response.headers, started, received)
        value = json.loads(response.read().decode("utf-8"), parse_float=decimal_json_float if decimal_floats else float,
                           **({"object_pairs_hook": collect_pairs} if redirect or observe_regular_identity else {}))
    if not isinstance(value, dict):
        raise RuntimeError("JSON response is not an object")
    if observe_regular_identity:
        meta = value.get("meta")
        if ((isinstance(value, _JSONWithIdentityDuplicates) and "meta" in value.repeated)
                or (isinstance(meta, _JSONWithIdentityDuplicates)
                    and meta.repeated.intersection({"symbol", "interval"}))):
            return _AmbiguousRegularIdentityJSON(value)
        if isinstance(value, _JSONWithIdentityDuplicates):
            value = dict(value)
    if exact_endpoint and not duplicate:
        exact = _ExactUnambiguousJSON(value)
        if quota is not None:
            exact.provider_quota_observation = quota
        return exact
    return value


def _budget_path(store_root: Path, trade_date: str) -> Path:
    return store_root / "collector-state" / trade_date[:7] / f"{trade_date}-twelve-data-budget.json"


def _load_budget_state(path: Path, trade_date: str) -> dict[str, Any]:
    if path.exists():
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("trade_date") != trade_date:
            raise RuntimeError(f"invalid budget state: {path}")
        return value
    return {"schema_version": 1, "trade_date": trade_date, "credits": 0, "minutes": {}}


def wait_for_twelve_budget(
    store_root: Path,
    trade_date: str,
    *,
    per_day: int,
    per_minute: int,
    deadline: float | None = None,
) -> None:
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("budget wait deadline exceeded")
        path = _budget_path(store_root, trade_date)
        now = datetime.now(timezone.utc)
        minute = now.strftime("%Y-%m-%dT%H:%MZ")
        state = _load_budget_state(path, trade_date)
        if int(state.get("credits", 0)) >= per_day:
            raise BudgetExceeded(f"Twelve Data daily budget exhausted: {per_day}")
        if int((state.get("minutes") or {}).get(minute, 0)) < per_minute:
            return
        delay = max(1.0, 61.0 - now.second - now.microsecond / 1_000_000.0)
        if deadline is not None and time.monotonic() + delay >= deadline:
            raise TimeoutError("budget wait deadline exceeded")
        time.sleep(delay)


def consume_twelve_credit(
    store_root: Path,
    trade_date: str,
    *,
    amount: int,
    per_day: int,
    per_minute: int,
) -> None:
    path = _budget_path(store_root, trade_date)
    now = datetime.now(timezone.utc)
    minute = now.strftime("%Y-%m-%dT%H:%MZ")
    state = _load_budget_state(path, trade_date)
    day_after = int(state.get("credits", 0)) + amount
    minute_after = int((state.get("minutes") or {}).get(minute, 0)) + amount
    if day_after > per_day:
        raise BudgetExceeded(f"Twelve Data daily budget exceeded: {day_after}>{per_day}")
    if minute_after > per_minute:
        raise BudgetExceeded(f"Twelve Data minute budget exceeded: {minute_after}>{per_minute}")
    state["credits"] = day_after
    state.setdefault("minutes", {})[minute] = minute_after
    state["minutes"] = dict(sorted(state["minutes"].items())[-16:])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def _asset_class(watchlist: Mapping[str, Any], symbol: str, default: str = "etf") -> str:
    meta = (watchlist.get("instruments", {}) or {}).get(symbol, {}) or {}
    return str(meta.get("asset_class") or default)


def _intraday_universe(
    watchlist: Mapping[str, Any],
    completeness: Mapping[str, Any],
) -> list[tuple[str, str]]:
    symbols: dict[str, str] = {}
    for symbol in watchlist.get("core_watchlist", []) or []:
        symbols[str(symbol).upper()] = _asset_class(watchlist, str(symbol), "stocks")
    benchmarks = ((completeness.get("minute_matrix_requirements") or {}).get("tracked_benchmarks") or [])
    for symbol in benchmarks:
        symbols.setdefault(str(symbol).upper(), _asset_class(watchlist, str(symbol), "etf"))
    return sorted(symbols.items())


def _daily_universe(
    watchlist: Mapping[str, Any],
    completeness: Mapping[str, Any],
) -> list[tuple[str, str]]:
    symbols = dict(_intraday_universe(watchlist, completeness))
    sectors = ((completeness.get("sector_close_capability") or {}).get("exact_sector_etfs") or [])
    for symbol in sectors:
        symbols.setdefault(str(symbol).upper(), _asset_class(watchlist, str(symbol), "etf"))
    return sorted(symbols.items())


def _identity_effective_date(watchlist: Mapping[str, Any], symbol: str) -> str | None:
    meta = (watchlist.get("instruments", {}) or {}).get(symbol, {}) or {}
    value = meta.get("ticker_effective_at")
    return str(value) if value else None


class _DailyResponseIdentityConflict(MarketDataConflict):
    pass


class _NormalizedDailyRows(list):
    """Keep provider identity proof out of normalized row fields."""

    def __init__(self, rows, *, verified_identity, identity_conflict=False,
                 missing_volume_dates=(), invalid_numeric_dates=(), explicit_identity_conflict=False):
        super().__init__(rows)
        self.verified_identity = verified_identity
        self.identity_conflict = identity_conflict
        self.explicit_identity_conflict = explicit_identity_conflict
        self.missing_volume_dates = frozenset(missing_volume_dates)
        self.invalid_numeric_dates = frozenset(invalid_numeric_dates)


def _approved_daily_identity(symbol, profiles):
    """The normal universe and a public profile do not establish a daily MIC or basis."""
    row = profiles.get(symbol)
    if row is None:
        return None
    if (not isinstance(row, dict)
            or set(row) != {'exchange', 'mic_code', 'type', 'adjust', 'basis_mode', 'venue_sources'}
            or not isinstance(row['exchange'], str) or not re.fullmatch(r'[A-Za-z0-9 .&-]{1,40}', row['exchange'])
            or not isinstance(row['mic_code'], str) or not re.fullmatch(r'[A-Z0-9]{4}', row['mic_code'])
            or row['type'] not in {'ETF', 'Common Stock'}
            or row['adjust'] != 'splits' or row['basis_mode'] != 'witnessed_same_axis_only'
            or not isinstance(row['venue_sources'], list) or not row['venue_sources']
            or any(not isinstance(url, str) or not url.startswith('https://')
                   for url in row['venue_sources'])):
        raise ValueError('invalid approved daily response identity')
    return {k: row[k] for k in ('exchange', 'mic_code', 'type', 'adjust')}


def _daily_response_identity(symbol, meta, approved_identity):
    response_identity = None
    identity_conflict = False
    explicit_identity_conflict = False
    if approved_identity is not None:
        expected = {'symbol': symbol, 'interval': '1day', 'currency': 'USD',
                    'exchange_timezone': 'America/New_York',
                    **{k: approved_identity[k] for k in ('exchange', 'mic_code', 'type')}}
        basis_fields = ('adjust', 'adjustment', 'adjustment_semantics', 'adjusted')
        exact_fields = {k:v for k,v in expected.items() if k != 'type'}
        def wrong_type(value):
            return not isinstance(value, str) or value.casefold() != expected['type'].casefold()
        if isinstance(meta, dict):
            explicit_identity_conflict = (
                any(k in meta and meta[k] != v for k,v in exact_fields.items())
                or ('type' in meta and wrong_type(meta['type']))
                or any(k in meta and meta[k] != approved_identity['adjust'] for k in basis_fields))
        if (not isinstance(meta, dict) or explicit_identity_conflict
                or any(k not in meta for k in expected)):
            identity_conflict = True
        else:
            response_identity = {
                **expected, 'type': meta['type'],
                # Same ordinary provider request. A documented default is not
                # a returned adjustment or cross-basis authorization.
                'documented_default_adjust': approved_identity['adjust'],
                'returned_basis_fields': {k: meta[k] for k in basis_fields if k in meta},
            }
    return response_identity, identity_conflict, explicit_identity_conflict


def fetch_twelve_daily(
    symbol: str,
    api_key: str,
    access: Mapping[str, Any],
    *,
    outputsize: int,
    strict_scheduled_wire: bool = False,
    approved_identity: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    spec = access["twelve_data_basic"]
    params = urllib.parse.urlencode(
        {
            "symbol": symbol,
            "interval": spec["interval_daily"],
            "outputsize": outputsize,
            "apikey": api_key,
            "format": "JSON",
        }
    )
    url = f"{spec['base_url']}{spec['time_series_path']}?{params}"
    transport_options = {"decimal_floats": True} if strict_scheduled_wire else {}
    if (strict_scheduled_wire and spec["base_url"] == "https://api.twelvedata.com"
            and spec["time_series_path"] == "/time_series"):
        transport_options.update(track_final_identity=True, observe_twelve_quota=True)
    payload = _http_json(url, timeout=int(access["http"]["timeout_seconds"]),
                         user_agent=str(access["http"]["user_agent"]), **transport_options)
    if payload.get("status") == "error":
        if ("observe_twelve_quota" in transport_options and isinstance(payload, _ExactUnambiguousJSON)
                and type(payload.get("code")) is int and payload["code"] == 429):
            raise _TwelveRateLimited("Twelve Data rate limited")
        raise RuntimeError(str(payload.get("message") or "Twelve Data error"))
    response_identity, identity_conflict, explicit_identity_conflict = _daily_response_identity(
        symbol, payload.get("meta"), approved_identity)
    malformed = False
    bars: list[dict[str, Any]] = []
    missing_volume, invalid_numeric, raw_dates = set(), set(), set()
    for row in payload.get("values") or []:
        raw_date = row.get("datetime") if isinstance(row, dict) else None
        day = raw_date[:10] if isinstance(raw_date, str) and re.match(r"^\d{4}-\d{2}-\d{2}", raw_date) else None
        if day is not None:
            if day in raw_dates or raw_date != day:
                invalid_numeric.add(day)
            raw_dates.add(day)
        try:
            bar = {
                "trade_date": str(row["datetime"])[:10],
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]) if row.get("volume") not in (None, "") else 0.0,
            }
        except (KeyError, TypeError, ValueError, OverflowError):
            malformed = True
            if day is not None:
                invalid_numeric.add(day)
            continue
        if row.get("datetime") != bar["trade_date"] or any(type(row.get(key)) is bool for key in (*OHLC, 'volume')):
            malformed = True
        raw_volume = row.get("volume")
        if raw_volume in (None, ""):
            missing_volume.add(bar["trade_date"])
        else:
            try:
                number = Decimal(str(raw_volume))
                if (type(raw_volume) is bool or not number.is_finite() or number < 0
                        or number != number.to_integral_value()
                        or number != Decimal.from_float(bar["volume"])):
                    invalid_numeric.add(bar["trade_date"])
            except (InvalidOperation, ValueError):
                invalid_numeric.add(bar["trade_date"])
        if any(type(row.get(key)) is bool for key in OHLC):
            invalid_numeric.add(bar["trade_date"])
        bars.append(bar)
    result = _NormalizedDailyRows(sorted(bars, key=lambda x: x["trade_date"]),
                                  verified_identity=response_identity if not malformed else None,
                                  identity_conflict=identity_conflict, missing_volume_dates=missing_volume,
                                  invalid_numeric_dates=invalid_numeric,
                                  explicit_identity_conflict=explicit_identity_conflict)
    if isinstance(payload, _ExactUnambiguousJSON):
        result.provider_quota_observation = getattr(payload, "provider_quota_observation", None)
    return result


def _series_index_path(store_root: Path, provider: str, symbol: str) -> Path:
    return store_root / "series" / "daily" / provider / symbol.upper() / "_index.json"


def _store_source_reference(store_root: Path, symbol: str, trade_date: str) -> dict[str, Any]:
    index_path = _series_index_path(store_root, TWELVE_PROVIDER, symbol)
    index_bytes = index_path.read_bytes()
    index = json.loads(index_bytes)
    row_number = None
    shard_ref = None
    for shard in index.get("shards", []):
        shard_path = index_path.parent / str(shard["path"])
        shard_doc = json.loads(shard_path.read_text(encoding="utf-8"))
        for offset, row in enumerate(shard_doc.get("records", [])):
            if row.get("trade_date") == trade_date:
                row_number = int(shard["start"]) + offset
                shard_ref = {
                    "path": shard_path.relative_to(store_root).as_posix(),
                    "blob_sha": git_blob_sha_bytes(shard_path.read_bytes()),
                }
                break
        if shard_ref:
            break
    return {
        "provider": TWELVE_PROVIDER,
        "index_path": index_path.relative_to(store_root).as_posix(),
        "index_blob_sha": git_blob_sha_bytes(index_bytes),
        "row_number": row_number,
        "shard": shard_ref,
    }


def _conflict_record(
    *, store_root: Path, symbol: str, old: Mapping[str, Any], new: Mapping[str, Any],
    outputsize: int, effective_date: str | None, trade_date: str,
    access: Mapping[str, Any],
) -> dict[str, Any]:
    differences = []
    for field in _DAILY_BAR_FIELDS:
        old_value = old.get(field)
        new_value = new.get(field)
        if type(old_value) is not type(new_value) or old_value != new_value:
            differences.append({
                "field": field,
                "old_type": type(old_value).__name__,
                "old_value": old_value,
                "old_sha256": json_sha256({"type": type(old_value).__name__, "value": old_value}),
                "new_type": type(new_value).__name__,
                "new_value": new_value,
                "new_sha256": json_sha256({"type": type(new_value).__name__, "value": new_value}),
            })
    return {
        "symbol": symbol,
        "trade_date": str(new["trade_date"]),
        "fields": differences,
        "old_row_sha256": json_sha256(dict(old)),
        "new_row_sha256": json_sha256(dict(new)),
        "store_source": _store_source_reference(store_root, symbol, str(new["trade_date"])),
        "request_parameters": {
            "provider": TWELVE_PROVIDER,
            "endpoint_host": urllib.parse.urlparse(str(access["twelve_data_basic"]["base_url"])).hostname,
            "endpoint_path": str(access["twelve_data_basic"]["time_series_path"]),
            "symbol": symbol,
            "interval": str(access["twelve_data_basic"]["interval_daily"]),
            "outputsize": outputsize,
            "format": "JSON",
            "trade_date_exclusive_upper_bound": trade_date,
            "identity_effective_from": effective_date,
        },
    }


def _write_private_eod_diagnostic(
    *, store_root: Path, trade_date: str, result: dict[str, Any], diagnostics: list[dict[str, Any]],
    conflict_count: int, price_packet_candidates: Mapping[str, str] | None = None,
    provider_quota_observation: Mapping[str, Any] | None = None,
) -> None:
    request_id = os.environ.get("MARKET_DATA_REQUEST_ID", "")
    invocation_id = "-".join(filter(None, (
        os.environ.get("GITHUB_RUN_ID"), os.environ.get("GITHUB_RUN_ATTEMPT")
    ))) or request_id or "local"
    token = hashlib.sha256(invocation_id.encode("utf-8")).hexdigest()[:16]
    relative = Path("collector-state") / trade_date[:7] / f"{trade_date}-previous_session_eod-{token}-conflicts.json"
    payload = {
        "schema_version": 1,
        "diagnostic_authority": "non_authoritative_conflict_evidence",
        "trade_date": trade_date,
        "invocation": {
            "request_id": request_id or None,
            "invocation_id": invocation_id,
            "repository": os.environ.get("GITHUB_REPOSITORY"),
            "workflow": os.environ.get("GITHUB_WORKFLOW"),
            "run_id": os.environ.get("GITHUB_RUN_ID"),
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
            "event": os.environ.get("GITHUB_EVENT_NAME"),
            "mode": "previous_session_eod",
        },
        "compute_sha": os.environ.get("MARKET_DATA_COMPUTE_SHA"),
        "store_input_sha": os.environ.get("MARKET_DATA_STORE_INPUT_SHA"),
        "symbols_requested": result.get("symbols_requested", 0),
        "failure_target_count": len(result.get("failures", [])),
        **({"ordinary_target_progress": {
            key: result[key] for key in ("accounting_et_date", "target_eod_session",
                "target_already_qualified_count", "target_eod_unqualified_count", "target_eod_not_applicable_count",
                "target_eod_status")
        }} if "target_eod_status" in result else {}),
        "conflict_record_count": conflict_count,
        **({key: result[key] for key in (
            "deferred_historical_revision_count", "unresolved_historical_revision_count")}
           if "deferred_historical_revision_count" in result else {}),
        "conflict_diagnostic_record_count": len(diagnostics),
        "conflict_diagnostics_truncated": conflict_count > len(diagnostics),
        "conflicts": diagnostics,
    }
    pre_origin_file = os.environ.get('ORDINARY_PRE_ORIGIN_FILE')
    if pre_origin_file:
        from scripts import ordinary_eod_pre_catchup as catchup
        path = Path(os.environ['RUNNER_TEMP']) / catchup.STATE_FILE
        if Path(pre_origin_file) != path:
            raise ValueError('ordinary pre-catchup origin path mismatch')
        origin = catchup.load_binding(path, env=os.environ, pin=payload['compute_sha'], now=catchup.O.H._clock())
        if (trade_date != origin['accounting_day'] or request_id != catchup.request_id(origin)
                or result.get('target_eod_session') != origin['target_session']
                or payload['invocation']['workflow'] != catchup.O.SIBLING_WORKFLOW_NAME):
            raise ValueError('ordinary pre-catchup origin does not match the real invocation')
        payload['ordinary_pre_origin'] = origin['origin']
    if provider_quota_observation is not None:
        payload["provider_quota_observation"] = dict(provider_quota_observation)
    for key in ("ordinary_input_price_states", "ordinary_final_price_states", "primary_budget_unavailable"):
        if key in result:
            payload[key] = result[key]
    if price_packet_candidates:
        payload["retained_price_packet_candidates"] = dict(price_packet_candidates)
    destination = store_root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    result["result_state_path"] = relative.as_posix()


def _load_daily_basis_owner(store_root, trade_date):
    filename = os.environ.get("DAILY_BASIS_DELEGATION_FILE", "")
    if not filename:
        return {}
    import sys
    repository_root = str(Path(__file__).resolve().parents[1])
    if repository_root not in sys.path:
        sys.path.insert(0, repository_root)
    from scripts.daily_basis_delegation import load_daily_basis_owner
    return load_daily_basis_owner(store_root, trade_date, filename, dict(os.environ))


def _can_defer_daily_revision(existing, eligible, conflict, trade_date, fetched, blocked_volume_dates,
                              local_missing_dates=(), source_missing_dates=(), *, max_tail_sessions=3):
    """Append a bounded consecutive tail; never revise any retained prices."""
    if not isinstance(fetched, _NormalizedDailyRows) or not fetched.verified_identity:
        return False
    days = sorted(missing_repair_sessions(trade_date))
    if len(days) < 4 or not existing:
        return False
    tail = existing[-1]['trade_date']
    targets = [day for day in days if day > tail]
    if not 1 <= len(targets) <= max_tail_sessions or len(days) < 3 + len(targets):
        return False
    anchors = days[-len(targets)-3:-len(targets)]
    current = {row['trade_date']: row for row in eligible}
    if (len(current) != len(eligible) or tail != anchors[-1]
            or [day for day in current if day > tail] != targets):
        return False
    prior = {row['trade_date']: row for row in existing}
    def anchor_overlap(day):
        if day in local_missing_dates or day in source_missing_dates:
            return compare_source_volume_overlap(prior[day], current[day],
                old_absent=day in local_missing_dates or (day in blocked_volume_dates
                    and "volume" not in prior[day]), new_absent=day in source_missing_dates)
        return _ordinary_daily_overlap(prior[day], current[day], blocked_old_volume=day in blocked_volume_dates)
    if len(conflict) != 1:
        return False
    old, new, classification = conflict[0]
    conflict_day = old["trade_date"]
    if (conflict_day not in days or conflict_day > tail or new.get("trade_date") != conflict_day
            or old["close"] != new["close"]
            or classification["classification"] != "PRICE_REVISION"
            or not set(classification["changed_fields"]).issubset({"open", "high", "low", "volume"})):
        return False
    # Use the same three sessions. The single bounded revision may be one of
    # them only if its retained close is identical; other anchors still match
    # in all prices. This never edits an anchor or admits a second revision.
    for day in anchors:
        if day not in current or day not in prior:
            return False
        if day == conflict_day:
            if prior[day] != old or current[day] != new:
                return False
        elif not anchor_overlap(day)['price_eligible']:
            return False
    # Decimal comparison avoids binary rounding at the explicit bound.
    def relative(a, b):
        a, b = Decimal(str(a)), Decimal(str(b))
        return abs(b - a) / a
    if any(relative(old[k], new[k]) > Decimal("0.0025") for k in OHLC):
        return False
    # The same ticker's three retained sessions establish the price axis.
    # Check each complete trailing session against the immediately preceding close.
    previous_close = prior[tail]["close"]
    for target in targets:
        row = current[target]
        if any(relative(previous_close, row[k]) > Decimal("0.20") for k in OHLC):
            return False
        previous_close = row["close"]
    return True


def _ordinary_daily_overlap(old, new, *, blocked_old_volume):
    if blocked_old_volume and "volume" not in old and "volume" in new:
        # Compare OHLC on a temporary copy only. The captured volume is still
        # validated and kept blocked; it is never restored to stored rows.
        result = classify_daily_overlap(dict(old, volume=new["volume"]), dict(new))
        if result["classification"] == "EQUIVALENT":
            return dict(result, classification="VOLUME_ONLY", changed_fields=["volume"])
    return classify_daily_overlap(dict(old), dict(new))


def _retain_daily_response_packet(root: Path, target: Path, payload: bytes) -> bool:
    """Return true only for a new packet; reuse exact immutable bytes in place."""
    directories = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = target.relative_to(root).parts
    if not parts or any(part == ".." for part in parts):
        raise MarketDataConflict("normalized daily evidence path invalid")
    parent = os.open(root, directories)
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, dir_fd=parent)
            except FileExistsError:
                pass
            child = os.open(part, directories, dir_fd=parent)
            os.close(parent)
            parent = child

        name = parts[-1]
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o666, dir_fd=parent)
        except FileExistsError:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_size != len(payload)
                        or handle.read(len(payload) + 1) != payload):
                    raise MarketDataConflict("retained normalized daily evidence differs")
                named = os.stat(name, dir_fd=parent, follow_symlinks=False)
                final = os.fstat(handle.fileno())
                def identity(meta):
                    return (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mode,
                            meta.st_ctime_ns, meta.st_mtime_ns)
                if identity(info) != identity(named) or identity(info) != identity(final):
                    raise MarketDataConflict("retained normalized daily evidence moved")
            return False
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        return True
    finally:
        os.close(parent)


def collect_previous_session_eod(
    *,
    trade_date: str,
    store_root: Path,
    watchlist: Mapping[str, Any],
    completeness: Mapping[str, Any],
    config: Mapping[str, Any],
    access: Mapping[str, Any],
    verified_gap_sessions: frozenset[str] | None = None,
    scheduled_target_guard: bool = False,
    now_et: datetime | None = None,
) -> dict[str, Any]:
    # New behavior requires an explicitly deployed policy; absent preserves legacy.
    revision_policy=config['collector']['twelve_data_daily'].get('overlap_revision_policy')
    if revision_policy not in (None,'price_only_volume_blocked_v1'):
        raise ValueError('unsupported daily revision policy')
    price_only=revision_policy=='price_only_volume_blocked_v1'
    gap_policy=config['collector']['twelve_data_daily'].get('ordinary_missing_repair_policy')
    if gap_policy not in (None, 'active_shard_gap_fill_v1') or (gap_policy and not price_only):
        raise ValueError('unsupported ordinary missing repair policy')
    defer_policy=config['collector']['twelve_data_daily'].get('historical_revision_defer_policy')
    if defer_policy not in (None, 'witnessed_frontier_one_small_nonclose_revision_v1') or (defer_policy and not gap_policy):
        raise ValueError('unsupported historical daily revision defer policy')
    identity_profiles = config['collector']['twelve_data_daily'].get('historical_revision_identity_profiles', {})
    if not isinstance(identity_profiles, dict) or (identity_profiles and not defer_policy):
        raise ValueError('unsupported historical revision identity profiles')
    approved_identities = {symbol: _approved_daily_identity(symbol, identity_profiles)
                           for symbol in identity_profiles}
    required_identities = config['collector']['twelve_data_daily'].get('require_response_identity_for_symbols', [])
    if (not isinstance(required_identities, list)
            or any(not isinstance(symbol, str) or approved_identities.get(symbol) is None
                   for symbol in required_identities)
            or len(set(required_identities)) != len(required_identities)):
        raise ValueError('required ordinary daily identity must name distinct approved profiles')
    required_identities = frozenset(required_identities)
    key = os.environ.get("TWELVE_DATA_API_KEY")
    if not key and not scheduled_target_guard:
        return {
            "mode": "previous_session_eod",
            "status": "secret_missing",
            "changed_series": 0,
            "bootstrapped_series": 0,
            "failures": [],
        }

    budget = config["collector"]["budgets"]["twelve_data_basic"]
    outputsize = int(config["collector"]["twelve_data_daily"]["history_outputsize"])
    bootstrap_minimum = int(config["collector"]["twelve_data_daily"]["bootstrap_minimum_records"])

    changed_series = 0
    bootstrapped_series = 0
    failures: list[dict[str, Any]] = []
    conflict_diagnostics: list[dict[str, Any]] = []
    conflict_record_count = 0
    deferred_revision_count = 0
    volume_revision_count = 0
    volume_blocked_symbols: list[str] = []
    volume_quarantined_series = 0
    representation_only_count = 0
    price_packet_candidates: dict[str, str] = {}
    latest_provider_quota = None
    universe = _daily_universe(watchlist, completeness)
    # The scheduled ordinary universe excludes native SOXX regardless of its
    # catalog, optional owner configuration, or result. Scope is not a receipt.
    native_excluded = []
    if scheduled_target_guard:
        native_excluded = [symbol for symbol, _ in universe if symbol == "SOXX"]
        universe = [(symbol, kind) for symbol, kind in universe if symbol != "SOXX"]
        daily_basis_owner = {}
    else:
        daily_basis_owner = _load_daily_basis_owner(store_root, trade_date)
    delegated_daily_symbols = []
    if gap_policy and verified_gap_sessions is None:
        # Planned sessions alone cannot rule out unscheduled market closures.
        # Require a usable pre-existing daily fact from both index ETFs; this
        # function takes no extra quote requests and never uses the batch's new rows.
        planned = missing_repair_sessions(trade_date)
        witnesses = []
        for benchmark in ('SPY', 'QQQ') if planned else ():
            try:
                rows = read_daily_series(store_root, provider=TWELVE_PROVIDER, symbol=benchmark, last_sessions=80)
                witnesses.append({row['trade_date'] for row in rows
                    if row['trade_date'] in planned and classify_daily_overlap(row, row)['price_eligible']})
            except (OSError, ValueError, TypeError, MarketDataConflict):
                witnesses.append(set())
        verified_gap_sessions = frozenset(set.intersection(*witnesses)) if witnesses else frozenset()
    verified_gap_sessions = verified_gap_sessions or frozenset()
    ordinary_target = None
    target_already_qualified_count = 0
    target_not_applicable_count = 0
    input_price_states: dict[str, str] = {}
    final_price_states: dict[str, str] = {}
    applicable_symbols: list[tuple[str, str, str | None]] = []
    primary_request_block_reason = None
    if scheduled_target_guard:
        accounting_clock = now_et or datetime.now(ET)
        if accounting_clock.utcoffset() is not None and accounting_clock.astimezone(ET).date().isoformat() == trade_date:
            ordinary_target = previous_eligible_eod_session(trade_date)

    def has_target(symbol, rows, segments, target):
        matches = [(i, row) for i, row in enumerate(rows) if row['trade_date'] == target]
        if len(matches) != 1:
            return False
        i, row = matches[0]
        if 'volume' not in row:
            verified_absence = row_local_source_volume_dates(rows, segments, symbol=symbol,
                read_packet=lambda path: read_local_source_volume_packet(store_root, path), wanted_dates={target})
            allowed = target in verified_absence or any(
                seg.get('volume_policy') == 'BLOCKED_UNRESOLVED'
                and type(seg.get('start')) is int and type(seg.get('end')) is int
                and 0 <= seg['start'] <= i <= seg['end'] < len(rows) for seg in segments
            )
            if not allowed:
                return False
            # Validation only; the Store row and disallowed volume are unchanged.
            row = dict(row, volume=0)
        return classify_daily_overlap(dict(row), dict(row))['price_eligible']

    for symbol, asset_class in universe:
        if symbol in daily_basis_owner:
            delegated_daily_symbols.append({"symbol": symbol, "status": daily_basis_owner[symbol]})
            continue
        target_aware = scheduled_target_guard and symbol != 'SOXX'
        if target_aware and ordinary_target is None:
            failures.append({"symbol":symbol,"reason":"target_eod_session_unavailable"})
            continue
        symbol_volume_blocked = False
        phase = "budget_check"
        try:
            assert_legacy_basis(store_root, provider=TWELVE_PROVIDER, symbol=symbol)
            prechecked = None
            if target_aware:
                effective = _identity_effective_date(watchlist, symbol)
                if effective is not None and ordinary_target < effective:
                    target_not_applicable_count += 1
                    continue
                applicable_symbols.append((symbol, asset_class, effective))
                phase = "stored_series_read"
                input_price_states[symbol] = "unverified"
                prechecked, prechecked_segments = read_affine_ordinary_daily_series(store_root,
                    provider=TWELVE_PROVIDER, symbol=symbol, asset_class=asset_class,
                    identity_effective_from=effective)
                input_price_states[symbol] = ordinary_input_price_state(prechecked, ordinary_target)
                if has_target(symbol, prechecked, prechecked_segments, ordinary_target):
                    target_already_qualified_count += 1
                    continue
                phase = "budget_check"
            if not key:
                # The primary request is unavailable, not the Store. Count
                # already-qualified targets without implying the provider ran.
                failures.append({"symbol":symbol,"reason":"primary_credential_unavailable"})
                continue
            if target_aware and primary_request_block_reason:
                failures.append({"symbol":symbol,"reason":primary_request_block_reason})
                continue
            wait_for_twelve_budget(
                store_root,
                trade_date,
                per_day=int(budget["hard_credits_per_day"]),
                per_minute=int(budget["hard_credits_per_minute"]),
            )
            consume_twelve_credit(
                store_root,
                trade_date,
                amount=1,
                per_day=int(budget["hard_credits_per_day"]),
                per_minute=int(budget["hard_credits_per_minute"]),
            )
            phase = "provider_fetch"
            approved_identity = approved_identities.get(symbol)
            fetch_options = {'approved_identity': approved_identity} if approved_identity else {}
            if target_aware and price_only:
                fetch_options['strict_scheduled_wire'] = True
                latest_provider_quota = {"status": "unknown"}
            fetched = fetch_twelve_daily(symbol, key, access, outputsize=outputsize, **fetch_options)
            if target_aware and price_only and isinstance(fetched, _NormalizedDailyRows):
                observation = getattr(fetched, "provider_quota_observation", None)
                if observation is not None and observation["accounting_et_date"] == trade_date:
                    latest_provider_quota = observation
            invalid_numeric_dates = (fetched.invalid_numeric_dates
                if target_aware and price_only and isinstance(fetched, _NormalizedDailyRows) else frozenset())
            effective = _identity_effective_date(watchlist, symbol)
            if target_aware and any(day <= ordinary_target and (effective is None or day >= effective)
                                    for day in invalid_numeric_dates):
                failures.append({"symbol":symbol,"reason":"eligible_daily_wire_numeric_invalid"})
                continue
            source_missing_dates = (fetched.missing_volume_dates
                if target_aware and price_only and isinstance(fetched, _NormalizedDailyRows) else frozenset())
            if source_missing_dates:
                if len({row["trade_date"] for row in fetched}) != len(fetched):
                    raise MarketDataConflict("duplicate daily response dates cannot bind missing-volume evidence")
                fetched = _NormalizedDailyRows(
                    [{k:v for k,v in row.items() if k != "volume" or row["trade_date"] not in source_missing_dates}
                     for row in fetched], verified_identity=fetched.verified_identity,
                    identity_conflict=fetched.identity_conflict, missing_volume_dates=source_missing_dates,
                    explicit_identity_conflict=fetched.explicit_identity_conflict)
            def qualified_payload_price(row):
                comparable = dict(row, volume=0) if row["trade_date"] in source_missing_dates else dict(row)
                return classify_daily_overlap(comparable, comparable)['price_eligible']
            packet_created = False
            if price_only:
                # Retain all normalized response rows BEFORE any comparison rejection.
                # This is not original HTTP bytes and does not recover past responses.
                retained=dict(schema_version=1,kind='normalized_daily_price_only_evidence',
                              symbol=symbol,execution_day=trade_date,records=fetched,
                              volume_policy='BLOCKED_UNRESOLVED')
                if isinstance(fetched, _NormalizedDailyRows) and fetched.verified_identity:
                    retained['verified_response_identity'] = fetched.verified_identity
                payload=canonical_bytes(retained)
                evidence_digest=hashlib.sha256(payload).hexdigest()
                relative=Path('collector-state')/trade_date[:7]/('price-only-'+evidence_digest+'.json')
                evidence_path=relative.as_posix()
                target=store_root/relative
                packet_created = _retain_daily_response_packet(store_root, target, payload)
            # Retained response bytes are diagnostic only. Check identity
            # before any packet candidate, repair, or series write.
            if isinstance(fetched, _NormalizedDailyRows) and fetched.explicit_identity_conflict:
                raise _DailyResponseIdentityConflict('explicit daily response identity or adjustment mismatch')
            if symbol in required_identities and (
                    not isinstance(fetched, _NormalizedDailyRows) or not fetched.verified_identity):
                raise _DailyResponseIdentityConflict('required daily response identity not established')
            eligible = [
                bar
                for bar in fetched
                if bar["trade_date"] < trade_date
                and (not target_aware or bar["trade_date"] <= ordinary_target)
                and (effective is None or bar["trade_date"] >= effective)
            ]
            if target_aware and not any(row['trade_date']==ordinary_target for row in eligible):
                failures.append({"symbol":symbol,"reason":"target_eod_session_missing"})
                continue
            if target_aware and not any(row['trade_date']==ordinary_target and
                    qualified_payload_price(row) for row in eligible):
                failures.append({"symbol":symbol,"reason":"target_eod_session_quality_invalid"})
                continue
            if not eligible:
                failures.append({"symbol": symbol, "reason": "no_eligible_previous_session_daily_rows"})
                continue

            if price_only:
                phase='price_only_quality_validation'
                if any(not qualified_payload_price(row) for row in eligible):
                    raise MarketDataConflict('price-only daily response quality invalid')
                # Discovery, not admission. Keep the original producer's
                # packet even if later overlap checks reject a series append.
                if packet_created:
                    price_packet_candidates[symbol] = evidence_path
            deferred = False
            overlap_classifications=[]
            witnessed_blocked_volume_absence = False
            index_path = _series_index_path(store_root, TWELVE_PROVIDER, symbol)
            existing: list[dict[str, Any]] = []
            repairs: list[tuple[dict | None, dict]] = []
            if index_path.exists():
                phase = "stored_series_read"
                existing = prechecked if prechecked is not None else read_daily_series(store_root, provider=TWELVE_PROVIDER, symbol=symbol)
                segments = []
                if price_only:
                    segments = json.loads(index_path.read_text(encoding="utf-8")).get("lineage_segments", [])
                    if not isinstance(segments, list) or any(not isinstance(segment, dict) for segment in segments):
                        raise MarketDataConflict("stored lineage schema invalid")
                    symbol_volume_blocked = any(
                        segment.get("ingest_kind") == "collector_price_only_revision_v1"
                        or segment.get("volume_policy") == "BLOCKED_UNRESOLVED"
                        for segment in segments
                    )
                existing_by_date = {row["trade_date"]: row for row in existing}
                blocked_intervals = [
                    (segment["start"], segment["end"]) for segment in segments
                    if segment.get("volume_policy") == "BLOCKED_UNRESOLVED"
                    and type(segment.get("start")) is int and type(segment.get("end")) is int
                    and 0 <= segment["start"] <= segment["end"] < len(existing)
                ]
                blocked_volume_dates = {
                    row["trade_date"] for i, row in enumerate(existing)
                    if "volume" not in row and any(start <= i <= end for start, end in blocked_intervals)
                }
                local_missing_dates = (row_local_source_volume_dates(existing, segments, symbol=symbol,
                    read_packet=lambda path: read_local_source_volume_packet(store_root, path),
                    wanted_dates={row["trade_date"] for row in eligible}) if price_only else set())
                phase = "historical_overlap_comparison"
                unresolved = []
                diagnostic_start = len(conflict_diagnostics)
                active_dates = set()
                if gap_policy:
                    shards = json.loads(index_path.read_bytes())['shards']
                    if shards and shards[-1]['sealed'] is False:
                        active_dates = {r['trade_date'] for r in existing[shards[-1]['start']:]}
                for row in eligible:
                    old = existing_by_date.get(row["trade_date"])
                    if old is not None:
                        source_absent = row["trade_date"] in source_missing_dates or row["trade_date"] in local_missing_dates
                        if source_absent:
                            # This compares only qualified prices; absence is not a revised volume.
                            classification = compare_source_volume_overlap(old, row,
                                old_absent=row["trade_date"] in local_missing_dates or (
                                    row["trade_date"] in blocked_volume_dates and "volume" not in old),
                                new_absent=row["trade_date"] in source_missing_dates)
                        else:
                            classification = _ordinary_daily_overlap(
                                old, row, blocked_old_volume=row["trade_date"] in blocked_volume_dates,
                            )
                        if row["trade_date"] in blocked_volume_dates and classification["price_eligible"]:
                            witnessed_blocked_volume_absence = True
                        overlap_classifications.append(dict(trade_date=row['trade_date'],**classification))
                        if price_only and 'volume' in classification['changed_fields']:
                            symbol_volume_blocked = True
                            volume_revision_count += 1
                        if price_only and not source_absent and classification['classification']=='EQUIVALENT' and canonical_bytes(old)!=canonical_bytes(row):
                            representation_only_count += 1
                    rejected=(old is not None and
                              (not classification['price_eligible'] if price_only else canonical_bytes(old)!=canonical_bytes(row)))
                    if gap_policy and old is not None and row['trade_date'] in active_dates and any(old.get(k) is None for k in OHLC):
                        filled, detail = fill_missing_regular_daily_fields(old, row)
                        if detail['filled']:
                            repairs.append((old, filled))
                            rejected = False
                    if (old is None and active_dates and row['trade_date'] in verified_gap_sessions
                            and min(active_dates) < row['trade_date'] < max(active_dates)):
                        repairs.append((None, {k: row[k] for k in ('trade_date', *OHLC)}))
                    if rejected:
                        unresolved.append((old, row, classification))
                        conflict_record_count += 1
                        if len(conflict_diagnostics) < MAX_CONFLICT_DIAGNOSTIC_RECORDS:
                            conflict_diagnostics.append(_conflict_record(
                                store_root=store_root,
                                symbol=symbol,
                                old=old,
                                new=row,
                                outputsize=outputsize,
                                effective_date=effective,
                                trade_date=trade_date,
                                access=access,
                            ))
                if symbol_volume_blocked:
                    volume_blocked_symbols.append(symbol)
                    if quarantine_daily_volume(store_root, provider=TWELVE_PROVIDER, symbol=symbol,
                            evidence_path=evidence_path, evidence_sha256=evidence_digest,
                            observed_trade_date=trade_date):
                        volume_quarantined_series += 1
                if unresolved:
                    if isinstance(fetched, _NormalizedDailyRows) and fetched.identity_conflict:
                        raise _DailyResponseIdentityConflict('explicit daily response identity or adjustment mismatch')
                    # Restore up to two trading weeks only for the two
                    # reviewed listings with mandatory exact response identity.
                    extended_tail = symbol in {"XLP", "XLRE"} and symbol in required_identities
                    if not (defer_policy and len(conflict_diagnostics) > diagnostic_start
                            and _can_defer_daily_revision(
                            existing, eligible, unresolved, trade_date, fetched, blocked_volume_dates,
                            local_missing_dates, source_missing_dates,
                            max_tail_sessions=10 if extended_tail else 3)):
                        raise MarketDataConflict("provider historical revision detected")
                    deferred = True
                    repairs.clear()
            elif len(eligible) < bootstrap_minimum:
                failures.append(
                    {
                        "symbol": symbol,
                        "reason": "insufficient_bootstrap_history",
                        "records": len(eligible),
                    }
                )
                continue

            last_date = existing[-1]["trade_date"] if existing else None
            new_rows = [row for row in eligible if last_date is None or row["trade_date"] > last_date]
            if repairs:
                phase = "active_daily_gap_fill"
                result = repair_active_daily_gaps(
                    store_root, provider=TWELVE_PROVIDER, symbol=symbol, asset_class=asset_class,
                    identity_effective_from=effective, execution_date=trade_date,
                    repairs=repairs, verified_gap_sessions=verified_gap_sessions,
                    evidence_path=evidence_path, evidence_sha256=evidence_digest,
                )
                if result.changed:
                    changed_series += 1
            if not new_rows:
                if target_aware:
                    phase = "stored_series_read"
                    post_rows, post_segments = read_affine_ordinary_daily_series(store_root,
                        provider=TWELVE_PROVIDER, symbol=symbol, asset_class=asset_class,
                        identity_effective_from=effective)
                    if not has_target(symbol, post_rows, post_segments, ordinary_target):
                        failures.append({"symbol":symbol,"reason":"target_eod_session_not_written"})
                continue

            lineage={"ingest_kind":"collector_previous_session_eod",
                     "ingest_trade_date":trade_date,"history_outputsize":outputsize}
            if price_only and (symbol_volume_blocked or deferred):
                lineage.update(ingest_kind='collector_price_only_revision_v1',
                               volume_policy='BLOCKED_UNRESOLVED',
                               normalized_evidence_path=evidence_path,
                               normalized_evidence_sha256=evidence_digest)
            if witnessed_blocked_volume_absence:
                new_rows = [{k: v for k, v in row.items() if k != "volume"} for row in new_rows]
            absence_lineage = (
                {"source_missing_volume_lineage": {"normalized_evidence_path": evidence_path,
                                                   "normalized_evidence_sha256": evidence_digest}}
                if not witnessed_blocked_volume_absence and any(r["trade_date"] in source_missing_dates for r in new_rows)
                else {})
            phase = "immutable_append"
            result = append_daily_bars(
                store_root,
                provider=TWELVE_PROVIDER,
                symbol=symbol,
                asset_class=asset_class,
                bars=new_rows,
                identity_effective_from=effective,
                series_semantics="daily_regular_ohlcv",
                adjustment_semantics="provider_reported",
                lineage=lineage,
                **absence_lineage,
            )
            if result.changed:
                if deferred:
                    deferred_revision_count += 1
                    if not symbol_volume_blocked:
                        volume_blocked_symbols.append(symbol)
                    for diagnostic in conflict_diagnostics[diagnostic_start:]:
                        diagnostic.update(disposition="deferred_preserve_prior_prices",
                                          appended_trade_date=new_rows[-1]["trade_date"],
                                          appended_trade_dates=[row["trade_date"] for row in new_rows],
                                          normalized_evidence_path=evidence_path,
                                          normalized_evidence_sha256=evidence_digest)
                changed_series += int(not repairs)
                if not existing:
                    bootstrapped_series += 1
        except BudgetExceeded:
            if not target_aware or phase != "budget_check":
                raise
            primary_request_block_reason = "primary_budget_unavailable"
            failures.append({"symbol":symbol,"reason":primary_request_block_reason})
        except _TwelveRateLimited:
            if not target_aware or phase != "provider_fetch":
                raise
            # The next run accounts independently. Do not change the local
            # ledger or interpret a provider 429 as daily quota exhaustion.
            primary_request_block_reason = "primary_rate_limited"
            failures.append({"symbol":symbol,"reason":primary_request_block_reason})
        except GapRepairRollbackError:
            raise
        except Exception as exc:
            failure = {"symbol": symbol, "reason": type(exc).__name__, "detail": str(exc)[:240]}
            if isinstance(exc, MarketDataConflict):
                # Classify only by the proven call phase, never by private provider data
                # or a substring of an exception message. Do not relax append-only.
                failure["reason_code"] = ("daily_response_identity_or_basis_conflict"
                    if isinstance(exc, _DailyResponseIdentityConflict) else {
                    "stored_series_read": "stored_series_integrity_conflict",
                    "price_only_quality_validation": "daily_price_quality_invalid",
                    "historical_overlap_comparison": "historical_provider_revision",
                    "immutable_append": "immutable_append_conflict",
                }.get(phase, "unclassified_market_data_conflict"))
            failures.append(failure)

    # Classify the staged Store after the primary pass, not its intake snapshot.
    # These candidates are not durable until normal Store publication succeeds.
    failed_symbols = {failure["symbol"] for failure in failures}
    for symbol, asset_class, effective in applicable_symbols:
        try:
            assert_legacy_basis(store_root, provider=TWELVE_PROVIDER, symbol=symbol)
            rows, segments = read_affine_ordinary_daily_series(store_root, provider=TWELVE_PROVIDER,
                symbol=symbol, asset_class=asset_class, identity_effective_from=effective)
            state = ordinary_input_price_state(rows, ordinary_target)
            if state == "target_present" and not has_target(symbol, rows, segments, ordinary_target):
                state = "unverified"
        except (OSError, ValueError, TypeError, MarketDataConflict):
            state = "unverified"
        final_price_states[symbol] = state
        if state != "target_present" and symbol not in failed_symbols:
            failures.append({"symbol":symbol,"reason":"target_eod_session_not_written"})

    result = {
        "mode": "previous_session_eod",
        "status": "ok" if not failures else "partial",
        "symbols_requested": len(universe),
        **({"daily_native_symbols_excluded":native_excluded} if scheduled_target_guard else {}),
        **({"accounting_et_date":trade_date, "target_eod_session":ordinary_target,
            "target_already_qualified_count":target_already_qualified_count,
            "target_eod_status":("unavailable" if ordinary_target is None else
                "partial" if any(f["symbol"] != "SOXX" for f in failures) else "complete"),
            "target_eod_unqualified_count":sum(f["symbol"] != "SOXX" for f in failures),
            "target_eod_not_applicable_count":target_not_applicable_count,
            "ordinary_input_price_states":input_price_states,
            "ordinary_final_price_states":final_price_states,
            "primary_budget_unavailable":primary_request_block_reason is not None}
           if scheduled_target_guard else {}),
        "changed_series": changed_series,
        "bootstrapped_series": bootstrapped_series,
        "failure_target_count": len(failures),
        "conflict_record_count": conflict_record_count,
        **({"deferred_historical_revision_count": deferred_revision_count,
            "unresolved_historical_revision_count": conflict_record_count - deferred_revision_count}
           if defer_policy else {}),
        **({"price_only_volume_revision_count":volume_revision_count,
            "numeric_representation_only_count":representation_only_count,
            "volume_policy_scope":"per_symbol",
            "volume_blocked_symbols":volume_blocked_symbols,
            "volume_quarantined_series":volume_quarantined_series} if price_only else {}),
        "conflict_diagnostic_record_count": len(conflict_diagnostics),
        "conflict_diagnostics_truncated": conflict_record_count > len(conflict_diagnostics),
        "conflict_diagnostics": conflict_diagnostics,
        "failures": failures,
        **({"delegated_daily_symbols": delegated_daily_symbols} if delegated_daily_symbols else {}),
    }
    _write_private_eod_diagnostic(
        store_root=store_root,
        trade_date=trade_date,
        result=result,
        diagnostics=conflict_diagnostics,
        conflict_count=conflict_record_count,
        price_packet_candidates=price_packet_candidates,
        provider_quota_observation=latest_provider_quota,
    )
    return result


def fetch_nasdaq_regular(
    symbol: str,
    asset_class: str,
    trade_date: str,
    start_et: str,
    end_et: str,
    access: Mapping[str, Any],
) -> list[dict[str, Any]]:
    spec = access["nasdaq_public_intraday"]
    url = spec["regular_session_endpoint_template"].format(
        symbol=symbol.upper(),
        asset_class=asset_class,
    )
    payload = _http_json(
        url,
        timeout=int(access["http"]["timeout_seconds"]),
        user_agent=str(access["http"]["user_agent"]),
    )
    chart = ((payload.get("data") or {}).get("chart") or [])
    points_by_minute: dict[str, dict[str, Any]] = {}
    for point in chart:
        try:
            ts = datetime.fromtimestamp(int(point["x"]) / 1000, tz=timezone.utc).astimezone(ET)
            price = float(str(point["y"]).replace("$", "").replace(",", ""))
            volume = float(str(point.get("w", 0)).replace(",", ""))
        except (KeyError, TypeError, ValueError):
            continue
        if ts.strftime("%Y-%m-%d") != trade_date:
            continue
        hm = ts.strftime("%H:%M")
        if not (start_et <= hm < end_et):
            continue
        minute = ts.replace(second=0, microsecond=0).isoformat()
        candidate = {
            "symbol": symbol.upper(),
            "asset_class": asset_class,
            "session": "regular",
            "event_time": ts.isoformat(),
            "source_timestamp": ts.isoformat(),
            "last_sale": price,
            "reported_volume": volume,
        }
        prior = points_by_minute.get(minute)
        if prior is not None and prior != candidate:
            raise RuntimeError(f"multiple conflicting Nasdaq points in minute {symbol} {minute}")
        points_by_minute[minute] = candidate
    return [points_by_minute[key] for key in sorted(points_by_minute)]


def _verify_local_blob(store_root: Path, rel_path: str, expected_sha: str) -> dict[str, Any]:
    path = store_root / rel_path
    raw = path.read_bytes()
    actual = git_blob_sha_bytes(raw)
    if actual != expected_sha:
        raise StoreIntegrityError(f"blob mismatch {rel_path}: {actual} != {expected_sha}")
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise StoreIntegrityError(f"expected object {rel_path}")
    return value


def _load_prior_snapshot(
    store_root: Path,
    trade_date: str,
    stage: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    latest_path = store_root / "snapshots" / trade_date[:7] / trade_date / stage / "latest.json"
    if not latest_path.exists():
        return [], []
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    snapshot = _verify_local_blob(
        store_root,
        str(latest["snapshot_path"]),
        str(latest["snapshot_blob_sha"]),
    )
    refs = [dict(item) for item in snapshot.get("data_refs") or []]
    for ref in refs:
        _verify_local_blob(store_root, str(ref["path"]), str(ref["blob_sha"]))
    missing = [str(item) for item in snapshot.get("missing") or [] if isinstance(item, str)]
    return refs, missing


def _actual_cutoff_from_refs(store_root: Path, refs: Sequence[Mapping[str, Any]]) -> str | None:
    cutoffs: list[str] = []
    for ref in refs:
        try:
            doc = _verify_local_blob(store_root, str(ref["path"]), str(ref["blob_sha"]))
        except (FileNotFoundError, json.JSONDecodeError, StoreIntegrityError):
            continue
        value = doc.get("actual_data_cutoff")
        if isinstance(value, str) and value:
            cutoffs.append(value)
    return max(cutoffs) if cutoffs else None


def collect_regular_window(
    *,
    mode: str,
    stage: str | None,
    trade_date: str,
    start_et: str,
    end_et: str,
    store_root: Path,
    watchlist: Mapping[str, Any],
    completeness: Mapping[str, Any],
    access: Mapping[str, Any],
    symbols_override: Sequence[str] | None = None,
) -> dict[str, Any]:
    generated = datetime.now(ET).isoformat()
    universe = _intraday_universe(watchlist, completeness)
    if symbols_override is not None:
        allowed = {symbol.upper() for symbol in symbols_override}
        universe = [(symbol, asset_class) for symbol, asset_class in universe if symbol in allowed]

    max_workers = int(access["nasdaq_public_intraday"].get("max_workers", 4))
    results: dict[str, list[dict[str, Any]]] = {}
    failures: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(
                fetch_nasdaq_regular,
                symbol,
                asset_class,
                trade_date,
                start_et,
                end_et,
                access,
            ): (symbol, asset_class)
            for symbol, asset_class in universe
        }
        for future in as_completed(futures):
            symbol, _ = futures[future]
            try:
                points = future.result()
            except Exception as exc:
                points = []
                failures[symbol] = f"{type(exc).__name__}:{str(exc)[:160]}"
            results[symbol] = points

    capture_refs: list[dict[str, Any]] = []
    missing: list[str] = []
    for symbol, _asset_class_name in universe:
        points = results.get(symbol) or []
        if not points:
            missing.append(symbol)
            continue
        cid = f"{mode}-{symbol.lower()}-{datetime.now(ET).strftime('%H%M%S')}"
        rel, blob = write_capture(
            store_root,
            trade_date=trade_date,
            session="regular",
            provider=NASDAQ_PROVIDER,
            capture_id=cid,
            generated_at=generated,
            actual_data_cutoff=points[-1]["event_time"],
            window={"start": start_et, "end": end_et},
            feed_scope="nasdaq_public_chart_last_sale_volume_v1",
            qualified_facts=points,
        )
        capture_refs.append(
            {
                "path": rel,
                "blob_sha": blob,
                "kind": "regular_intraday_capture",
                "window": f"{start_et}-{end_et}",
            }
        )

    stage_name = stage or mode
    if stage_name == "open_30m":
        prior_stage = "open_15m"
    elif stage_name == "open_60m":
        prior_stage = "open_30m"
    elif stage_name == "close" and mode == "close":
        prior_stage = "open_60m"
    elif stage_name == "close" and mode in ("close_retry", "close_final"):
        prior_stage = "close"
    else:
        prior_stage = None

    prior_refs: list[dict[str, Any]] = []
    prior_missing: list[str] = []
    if prior_stage:
        prior_refs, prior_missing = _load_prior_snapshot(store_root, trade_date, prior_stage)

    if not capture_refs:
        return {
            "mode": mode,
            "status": "no_new_qualified_facts",
            "symbols_requested_in_increment": len(universe),
            "symbols_missing_in_increment": len(missing),
            "missing": missing,
            "failures": failures,
            "snapshot_written": False,
        }

    all_refs = prior_refs + capture_refs
    if stage_name in ("open_30m", "open_60m"):
        snapshot_missing = sorted(set(prior_missing) | set(missing))
    elif stage_name == "close" and mode in ("close_retry", "close_final"):
        snapshot_missing = sorted(set(missing))
    else:
        snapshot_missing = sorted(set(missing))

    sid = f"{mode}-{datetime.now(ET).strftime('%H%M%S-et')}"
    target_start = "09:30" if stage_name.startswith("open_") else start_et
    write_snapshot(
        store_root,
        stage=stage_name,
        trade_date=trade_date,
        snapshot_id=sid,
        generated_at=generated,
        data_refs=all_refs,
        coverage={
            "symbols_requested_in_increment": len(universe),
            "symbols_available_in_increment": len(capture_refs),
            "symbols_missing_in_increment": len(missing),
            "inherited_ref_count": len(prior_refs),
            "total_ref_count": len(all_refs),
        },
        missing=snapshot_missing,
        target_window={"start": target_start, "end": end_et},
        actual_data_cutoff=_actual_cutoff_from_refs(store_root, all_refs),
    )
    return {
        "mode": mode,
        "status": "ok" if not missing else "partial",
        "symbols_requested_in_increment": len(universe),
        "symbols_available_in_increment": len(capture_refs),
        "missing": missing,
        "failures": failures,
        "refs": len(all_refs),
        "snapshot_written": True,
    }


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
        ],
    )
    parser.add_argument("--trade-date")
    parser.add_argument("--scheduled-eod-target-guard",action="store_true")
    parser.add_argument("--store-root", default="sources/market-data")
    parser.add_argument("--watchlist", default="config/watchlist.json")
    parser.add_argument("--config", default="config/market-data-store.yaml")
    parser.add_argument("--access-config", default="config/market-data-collector-access.yaml")
    parser.add_argument("--data-completeness", default="config/data-completeness.yaml")
    args = parser.parse_args(argv)

    trade_date = args.trade_date or datetime.now(ET).strftime("%Y-%m-%d")
    store_root = Path(args.store_root)
    watchlist = load_json(args.watchlist)
    config = load_yaml(args.config)
    access = load_yaml(args.access_config)
    completeness = load_yaml(args.data_completeness)

    if args.mode == "previous_session_eod":
        result = collect_previous_session_eod(
            trade_date=trade_date,
            scheduled_target_guard=args.scheduled_eod_target_guard,
            store_root=store_root,
            watchlist=watchlist,
            completeness=completeness,
            config=config,
            access=access,
        )
    elif args.mode == "open_15m":
        result = collect_regular_window(
            mode="open_15m",
            stage=None,
            trade_date=trade_date,
            start_et="09:30",
            end_et="09:45",
            store_root=store_root,
            watchlist=watchlist,
            completeness=completeness,
            access=access,
        )
    elif args.mode == "open_30m":
        result = collect_regular_window(
            mode="open_30m",
            stage=None,
            trade_date=trade_date,
            start_et="09:45",
            end_et="10:00",
            store_root=store_root,
            watchlist=watchlist,
            completeness=completeness,
            access=access,
        )
    elif args.mode == "open_60m":
        result = collect_regular_window(
            mode="open_60m",
            stage=None,
            trade_date=trade_date,
            start_et="10:00",
            end_et="10:30",
            store_root=store_root,
            watchlist=watchlist,
            completeness=completeness,
            access=access,
        )
    elif args.mode in ("close", "close_retry", "close_final"):
        symbols_override = None
        if args.mode in ("close_retry", "close_final"):
            _refs, prior_missing = _load_prior_snapshot(store_root, trade_date, "close")
            if not prior_missing:
                print(
                    json.dumps(
                        {"mode": args.mode, "status": "nothing_missing", "changed": 0},
                        sort_keys=True,
                    )
                )
                return 0
            symbols_override = prior_missing
        result = collect_regular_window(
            mode=args.mode,
            stage="close",
            trade_date=trade_date,
            start_et="15:45",
            end_et="16:00",
            store_root=store_root,
            watchlist=watchlist,
            completeness=completeness,
            access=access,
            symbols_override=symbols_override,
        )
        result["terminal_semantics"] = (
            "timestamped_regular_session_last_sale_context_not_official_close"
        )
    else:
        result = {
            "mode": args.mode,
            "status": "no_qualified_live_premarket_adapter_registered",
            "changed": 0,
        }

    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
