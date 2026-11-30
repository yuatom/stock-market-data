"""Validate a late, independently retained TME window; emit metadata only."""
import argparse
import csv
from datetime import datetime
from decimal import Decimal
import hashlib
import hmac
import io
import json
from pathlib import Path
import re
import sys

MODE = "historical_retained_minute_reconstruction"

IDENTITY = {
    "schema_version": 1, "provider": "massive_stocks", "symbol": "TME",
    "listing_mic": "XNYS", "currency": "USD", "session": "regular",
    "trade_date": "2026-11-27", "window_start": "2026-11-27T12:45:00-05:00",
    "window_end_exclusive": "2026-11-27T13:00:00-05:00",
    "request_path": "/v2/aggs/ticker/TME/range/1/minute/1795801500000/1795802340000",
    "basis": "raw_unadjusted_full_source_capture",
    "observed_at_role": "upper_bound_of_completed_request_and_verification",
    "authority": "historical_supplement_not_point_in_time_or_canonical",
    "retention": "mutable_delete_on_license_loss", "data_format": "massive_mcp_csv_v1",
}
FIELDS = ["v", "vw", "o", "c", "h", "l", "t", "n"]
DECIMAL = re.compile(r"[0-9]{1,13}(?:\.[0-9]{1,12})?")
def check(statement, reason):
    if not statement:
        raise ValueError(reason)

def no_duplicates(items):
    result = {}
    for k, v in items:
        check(k not in result, "duplicate_key")
        result[k] = v
    return result

def stamp(s):
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    check(t.tzinfo is not None and t.utcoffset() is not None, "timezone_required")
    return t

def verified(path, expected_digest, mode, cutoff):
    check(mode == "historical-reconstruction", "point_in_time_not_allowed")
    check(re.fullmatch(r"[a-f0-9]{64}", expected_digest), "invalid_expected_digest")
    check(path.is_file() and not path.is_symlink(), "payload_not_available")
    with path.open("rb") as fh:
        raw = fh.read(8193)
    check(0 < len(raw) <= 8192, "invalid_payload_size")
    actual = hashlib.sha256(raw).hexdigest()
    check(hmac.compare_digest(actual, expected_digest), "digest_mismatch")
    row = json.loads(raw, object_pairs_hook=no_duplicates)
    check(type(row) is dict and set(row) == set(IDENTITY)|{"payload","observed_at","request_params"}, "invalid_envelope")
    check(type(row["schema_version"]) is int, "invalid_schema_version")
    for k, v in IDENTITY.items():
        check(row[k] == v, "identity_mismatch")
    args = row["request_params"]
    check(type(args) is dict and set(args) == {"adjusted","sort","limit"} and args["adjusted"] is False
          and args["sort"] == "asc" and type(args["limit"]) is int and args["limit"] == 15, "request_scope_mismatch")
    observed = stamp(row["observed_at"])
    check(observed > stamp(row["window_end_exclusive"]), "invalid_observation_time")
    check(observed <= stamp(cutoff), "observed_after_reconstruction_cutoff")
    records = list(csv.reader(io.StringIO(row["payload"]), strict=True))
    check(len(records) == 16 and records[0] == FIELDS, "incomplete_window")
    first_open = last_close = None
    for i, cols in enumerate(records[1:]):
        check(len(cols) == 8 and cols[6] == str(1795801500000 + 60000*i), "unexpected_minute")
        check(re.fullmatch(r"[1-9][0-9]{0,8}", cols[7]), "invalid_trade_count")
        check(all(DECIMAL.fullmatch(s) for s in cols[:6]), "invalid_numeric_value")
        volume,vwap,opening,close,high,low = map(Decimal,cols[:6])
        check(volume>0 and vwap>0 and 0<low<=min(opening,close)<=max(opening,close)<=high, "invalid_bar")
        if i == 0:
            first_open = opening
        last_close = close
    direction = "lower" if last_close < first_open else "higher" if last_close > first_open else "flat"
    return {"symbol":"TME","count":15,"digest":"sha256:"+actual,"provider":"massive_stocks",
            "observed_at":row["observed_at"],"usage":mode,"canonical":False,"window_direction":direction}

def main(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--mode", required=True, choices=(MODE,))
    parser.add_argument("--asset-file", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--usage", required=True)
    parser.add_argument("--reconstruction-cutoff", required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(verified(args.asset_file, args.sha256, args.usage, args.reconstruction_cutoff),sort_keys=True))
        return 0
    except ValueError as e:
        # Do not emit embedded payloads from JSON, parse or other unexpected exceptions.
        msg=str(e) if re.fullmatch(r"[a-z_]{3,70}",str(e)) else "malformed_payload"
        print(msg,file=sys.stderr)
        return 2
    except (OSError, TypeError, AttributeError, csv.Error):
        print("payload_unavailable_or_malformed",file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
