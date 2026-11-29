"""Offline candidate daily-bar normalization, inspired by Vibe-Research endpoints.

No transport, credentials, Store writes, activation, retries or report routing.
Input must be a separately retained raw response. Never splice these candidates
into another provider's history. Adjustment/identity qualification is downstream.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
import math
import re
import json
from zoneinfo import ZoneInfo

_FIELDS = ('open', 'high', 'low', 'close', 'volume')

def _number(value, field):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError('boolean numeric field')
    if field == 'volume':
        try:
            n = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError('invalid volume') from exc
        if not n.is_finite() or n < 0 or n != n.to_integral_value() or n > 2**63 - 1:
            raise ValueError('invalid integer volume')
        return int(n)
    try:
        n = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError('invalid numeric field') from exc
    if not n.is_finite() or n <= 0 or abs(n.adjusted()) > 100 or len(n.as_tuple().digits) > 64:
        raise ValueError('invalid numeric range or precision bound')
    # JSON-safe exact decimal text; never invent precision absent from input.
    return format(n, 'f')



def _result(provider, symbol, bars, as_of_date, identity):
    if not isinstance(symbol, str) or not re.fullmatch(r'[A-Z0-9][A-Z0-9.\-]{0,19}', symbol):
        raise ValueError('invalid explicit symbol')
    cutoff = date.fromisoformat(as_of_date)
    if not bars or len(bars) > 5000:
        raise ValueError('empty or excessive daily response')
    seen = set()
    for bar in bars:
        d = date.fromisoformat(bar['trade_date'])
        if d >= cutoff or d in seen:
            raise ValueError('duplicate or non-prior-session date')
        seen.add(d)
        if bar['close'] is None:
            raise ValueError('missing close')
        values = [Decimal(bar[k]) for k in ('open','close') if bar[k] is not None]
        if bar['high'] is not None and any(v > Decimal(bar['high']) for v in values):
            raise ValueError('OHLC high conflict')
        if bar['low'] is not None and any(v < Decimal(bar['low']) for v in values):
            raise ValueError('OHLC low conflict')
        if bar['low'] is not None and bar['high'] is not None and Decimal(bar['low']) > Decimal(bar['high']):
            raise ValueError('OHLC range conflict')
    ordered = sorted(bars,key=lambda b:b['trade_date'])
    flags = []
    for previous, current in zip(ordered, ordered[1:]):
        # Diagnostic only, NOT split inference or proof of continuity below threshold.
        with localcontext() as context:
            context.prec = 128  # Inputs have <=64 digits; integer cross-products are exact.
            current5 = Decimal(current['close']) * 5
            previous3 = Decimal(previous['close']) * 3
            previous7 = Decimal(previous['close']) * 7
            discontinuous = current5 < previous3 or current5 > previous7
        if discontinuous:
            flags.append({'trade_date':current['trade_date'],
                          'reason':'large_price_discontinuity_unexplained'})
    return {'schema_version':'secondary-daily-candidate/v1',
            'provider':provider,'symbol':symbol,'session':'regular','interval':'1d',
            'market_fact_authority':False,'promotion_required':True,
            'identity_verification':identity,'adjustment_semantics':'unverified_provider_observation',
            'official_close_claim':False,'volume_eligible':False,
            'technical_eligible':False,'technical_block_reason':'adjustment unverified',
            'price_encoding':'decimal_string','quality_flags':flags,
            'bars':ordered}


def normalize_yahoo(payload, *, symbol, as_of_date):
    """Normalize chart-v8 candidate observations without rounding price values."""
    try:
        chart=payload['chart']
        if chart.get('error') or len(chart['result']) != 1:
            raise ValueError('Yahoo error or ambiguous result')
        result=chart['result'][0]; meta=result['meta']
        if meta['symbol'] != symbol or meta['dataGranularity'] != '1d' or meta['currency'] != 'USD':
            raise ValueError('Yahoo identity/interval/currency mismatch')
        tz=ZoneInfo(meta['exchangeTimezoneName'])
        times=result['timestamp']; quotes=result['indicators']['quote']
        if len(quotes)!=1 or not isinstance(times,list) or len(times)>5000:
            raise ValueError('ambiguous or excessive arrays')
        q=quotes[0]
        for field in _FIELDS:
            if field in q and (not isinstance(q[field],list) or len(q[field]) != len(times)):
                raise ValueError('array length mismatch')
        bars=[]
        for i,t in enumerate(times):
            if isinstance(t,bool) or not isinstance(t,(int,float)) or not math.isfinite(t):
                raise ValueError('invalid timestamp')
            bar={'trade_date':datetime.fromtimestamp(t,tz).date().isoformat()}
            bar.update({k:_number(q[k][i] if k in q else None,k) for k in _FIELDS})
            bars.append(bar)
        return _result('yahoo_chart_candidate',symbol,bars,as_of_date,'payload_symbol')
    except (KeyError,TypeError,IndexError,OverflowError,AttributeError) as exc:
        raise ValueError('malformed Yahoo payload') from exc


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('duplicate JSON member')
        obj[key] = value
    return obj


def normalize_sina(raw, *, symbol, as_of_date):
    """Accept a JSON array or strict var(...) wrapper, never execute JavaScript.

    This endpoint lacks response security identity: request-bound only. It may
    be compared offline but cannot automatically become an eligible Store fact.
    """
    if not isinstance(raw,str) or len(raw.encode('utf-8')) > 8_000_000:
        raise ValueError('invalid or oversized response')
    text=raw.strip()
    observed_prefix = "/*<script>location.href='//sina.com';</script>*/"
    if text.startswith(observed_prefix):
        text=text[len(observed_prefix):].lstrip()
        if not text.startswith('var('):
            raise ValueError('unexpected Sina wrapper after observed prefix')
    if text.startswith('var(') and text.endswith(');'):
        text=text[4:-2]
    try:
        rows=json.loads(text, parse_float=Decimal, object_pairs_hook=_unique_object)
        if not isinstance(rows,list) or len(rows)>5000:
            raise ValueError('invalid row array')
        bars=[]
        for row in rows:
            bar={'trade_date':row['d']}
            bar.update({k:_number(row.get(short),k) for k,short in zip(_FIELDS,('o','h','l','c','v'))})
            bars.append(bar)
        return _result('sina_daily_candidate',symbol,bars,as_of_date,'request_bound_only')
    except (KeyError,TypeError,AttributeError) as exc:
        raise ValueError('malformed Sina payload') from exc


def _eodhd_daily_row(raw, trade_date):
    def reject_json_constant(_):
        raise ValueError

    if (type(raw) is not bytes or not 0 < len(raw) <= 24000
            or type(trade_date) is not str or date.fromisoformat(trade_date).isoformat() != trade_date):
        raise ValueError
    rows = json.loads(raw.decode("utf-8"), parse_float=Decimal,
                      parse_constant=reject_json_constant, object_pairs_hook=_unique_object)
    if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict:
        raise ValueError
    row = rows[0]
    if set(row) - {"date", "open", "high", "low", "close", "adjusted_close", "volume"}:
        raise ValueError
    if row.get("date") != trade_date:
        raise ValueError
    return row


def _eodhd_raw_price(row, field):
    if type(row.get(field)) not in (int, Decimal):
        raise ValueError
    price = _number(row[field], field)
    if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,24})?", price):
        raise ValueError
    return price


def read_eodhd_unadjusted_close(raw, *, provider_symbol, previous_session):
    """Parse the admitted SOXX lane's as-traded close, never the adjusted field."""
    try:
        if type(provider_symbol) is not str or provider_symbol != "SOXX.US":
            raise ValueError
        return _eodhd_raw_price(_eodhd_daily_row(raw, previous_session), "close")
    except (ValueError, TypeError, OverflowError, RecursionError, InvalidOperation):
        raise ValueError("EODHD prior-close candidate rejected") from None


def normalize_eodhd_regular_ohlc_candidate(raw, *, requested_provider_symbol, trade_date):
    """Decode separately held bytes; only the upstream request identifies a listing."""
    try:
        if type(requested_provider_symbol) is not str or not re.fullmatch(
                r"[A-Z0-9][A-Z0-9.-]{0,14}\.US", requested_provider_symbol):
            raise ValueError
        row = _eodhd_daily_row(raw, trade_date)
        ohlc = {field: _eodhd_raw_price(row, field) for field in ("open", "high", "low", "close")}
        o, h, low, c = (Decimal(ohlc[field]) for field in ("open", "high", "low", "close"))
        if not low <= min(o, c) <= max(o, c) <= h:
            raise ValueError
    except (ValueError, TypeError, OverflowError, RecursionError, InvalidOperation):
        raise ValueError("EODHD daily price candidate rejected") from None
    return {
        "schema_version": "secondary-regular-ohlc-candidate/v1",
        "provider": "eodhd_eod", "requested_provider_symbol": requested_provider_symbol,
        "trade_date": trade_date, "price_context": "provider_unadjusted_regular_ohlc",
        "ohlc": ohlc, "identity_verification": "request_bound_only",
        "market_fact_authority": False, "promotion_required": True,
        "official_close_claim": False, "volume_eligible": False, "technical_eligible": False,
    }


def bind_eodhd_regular_listing(candidate, listing_rows, *, expected):
    """Cross-check the documented composite-US listing; not an admission witness.

    A current provider listing is not point-in-time evidence for an old session.
    This conservative lane supports only independently identified NYSE Arca ETFs.
    """
    rejected = "EODHD separate listing observation rejected"
    try:
        if (type(expected) is not dict
                or set(expected) != {"symbol", "asset_class", "mic", "currency", "isin"}
                or expected["asset_class"] != "etf" or expected["mic"] != "ARCX"
                or expected["currency"] != "USD"
                or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", expected["symbol"])
                or not re.fullmatch(r"US[A-Z0-9]{9}[0-9]", expected["isin"])
                or type(candidate) is not dict
                or candidate.get("schema_version") != "secondary-regular-ohlc-candidate/v1"
                or candidate.get("provider") != "eodhd_eod"
                or candidate.get("requested_provider_symbol") != expected["symbol"] + ".US"
                or candidate.get("identity_verification") != "request_bound_only"
                or candidate.get("market_fact_authority") is not False
                or type(listing_rows) is not list or len(listing_rows) != 1
                or type(listing_rows[0]) is not dict):
            raise ValueError
        row = listing_rows[0]
        if any(row.get(k) != v for k, v in {
                "Code": expected["symbol"], "Country": "USA", "Exchange": "NYSE ARCA",
                "Currency": "USD", "Type": "ETF", "Isin": expected["isin"]}.items()):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError(rejected) from None
    return candidate | {"listing": dict(expected),
                        "identity_verification": "matches_separate_listing_observation",
                        "market_fact_authority": False}


def normalize_eodhd_prior_close(raw, *, provider_symbol, previous_session, report_date):
    """Project from already-held bytes. This is not request or source approval."""
    try:
        prior = date.fromisoformat(previous_session)
        report = date.fromisoformat(report_date)
        if prior.isoformat() != previous_session or report.isoformat() != report_date or prior >= report:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("EODHD prior-close candidate rejected") from None
    close=read_eodhd_unadjusted_close(raw,provider_symbol=provider_symbol,previous_session=previous_session)
    return {
        "schema_version": "secondary-prior-close-candidate/v1",
        "provider": "eodhd_eod", "provider_symbol": "SOXX.US", "symbol": "SOXX",
        "trade_date": previous_session, "report_date": report_date,
        "close_decimal": close, "price_context": "provider_unadjusted_daily_close",
        "identity_verification": "request_bound_only",
        "market_fact_authority": False, "promotion_required": True,
        "official_close_claim": False, "volume_eligible": False, "technical_eligible": False,
    }


def require_technical_eligibility(candidate):
    """Fail closed: this candidate module has no verified adjustment promotion path.

    Absence of a large jump is not evidence of split/dividend consistency.
    Callers cannot opt in by toggling metadata; promotion is a separate contract.
    """
    raise ValueError('adjustment unverified: candidate technical use is prohibited')
