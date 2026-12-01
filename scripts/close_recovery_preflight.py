"""Read an explicit, ended Close session at an exact Store checkout. Never dispatch."""
import argparse
import json
import os
import re
import subprocess
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from close_session_window import candidate_close_window
from reviewed_equity_calendar import scheduled_close

ET = ZoneInfo("America/New_York")
DATA = "data/market-data"


def assess(trade_date, now, read_coverage):
    if not isinstance(trade_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", trade_date):
        raise ValueError("explicit trade date required; cron delivery time is not date authority")
    day = date.fromisoformat(trade_date)
    close = scheduled_close(trade_date)
    if not close or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("verified trading calendar and a timezone-aware clock required")
    if now < datetime.combine(day, time.fromisoformat(close), tzinfo=ET):
        raise ValueError("target regular session has not ended")
    window = candidate_close_window(trade_date)
    scope = read_coverage(trade_date)
    status = ("exact_date_empty_symbol_gap" if scope["empty"] else
              "partial_window_requires_separate_supplement" if scope["partial"] else "nothing_missing")
    return {"trade_date": trade_date, "target_window": window, "status": status,
            "full_count": len(scope["full"]), "partial_count": len(scope["partial"]),
            "empty_symbols": scope["empty"], "dispatch_authorized": False}


def _git(checkout, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(checkout), *args],
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}, text=True,
    ).strip()


def _coverage_at(checkout, expected_sha, day):
    from collect_market_data import _live_close_retry_coverage, _live_close_universe
    from collection_universe import load_collection_universe

    def verify_checkout():
        if (Path(_git(checkout, "rev-parse", "--show-toplevel")).resolve() != checkout
                or _git(checkout, "rev-parse", "HEAD") != expected_sha
                or _git(checkout, "status", "--porcelain", "--untracked-files=all",
                        "--ignored=matching", "--", DATA)):
            raise ValueError("Store checkout must match the exact clean requested commit")
        root = checkout / DATA
        if root.resolve() != root or not root.is_dir():
            raise ValueError("market-data subtree is not a directory in the checkout")
        return root

    store_root = verify_checkout()
    universe = Path(__file__).resolve().parents[1] / "config" / "collection-universe.json"
    scope = _live_close_retry_coverage(store_root, day, _live_close_universe(load_collection_universe(universe)))
    verify_checkout()
    return scope


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--trade-date", required=True)
    p.add_argument("--store-checkout", required=True, type=Path)
    p.add_argument("--store-sha", required=True)
    args = p.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", args.store_sha):
        p.error("an immutable 40-character Store commit is required")
    try:
        result = assess(args.trade_date, datetime.now(ET), lambda day: _coverage_at(
            args.store_checkout.resolve(), args.store_sha, day))
    except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        p.exit(2, f"preflight unavailable: {exc}\n")
    print(json.dumps(result | {"store_sha": args.store_sha}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
