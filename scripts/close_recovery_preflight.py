"""Read an explicit, ended Close session from exact Store commit objects. Never dispatch."""
import argparse
import json
import os
import re
import subprocess
import tempfile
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
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1")
    return subprocess.check_output(
        ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(checkout), *args],
        env=env, stderr=subprocess.DEVNULL, timeout=30,
    )


def _exact_blob(checkout, commit, relative, *, expected=None, optional=False):
    if (not isinstance(relative, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", relative)
            or any(part in {"", ".", ".."} for part in relative.split("/"))):
        raise ValueError("invalid relative Store blob path")
    path = f"{DATA}/{relative}"
    entry = _git(checkout, "ls-tree", "-z", commit, "--", path)
    if not entry and optional:
        for index in range(1, len(relative.split("/"))):
            ancestor = f"{DATA}/" + "/".join(relative.split("/")[:index])
            node = _git(checkout, "ls-tree", "-z", commit, "--", ancestor)
            if not node:
                return None
            if not node.startswith(b"040000 tree "):
                raise ValueError("non-tree ancestor blocks exact Store lookup")
        return None
    parsed = re.fullmatch(rb"100644 blob ([0-9a-f]{40})\t" + re.escape(path.encode()) + rb"\x00", entry)
    if not parsed or (expected is not None and parsed[1].decode() != expected):
        raise ValueError("required exact Store blob missing or identity mismatch")
    blob = parsed[1].decode()
    size = int(_git(checkout, "cat-file", "-s", blob))
    if not 0 < size <= 2_000_000:
        raise ValueError("Store blob outside preflight size budget")
    raw = _git(checkout, "cat-file", "blob", blob)
    if len(raw) != size:
        raise ValueError("Store blob read incomplete")
    return raw


def _coverage_at(checkout, expected_sha, day):
    from collect_market_data import _live_close_retry_coverage, _live_close_universe
    from collection_universe import load_collection_universe

    try:
        exact = _git(checkout, "cat-file", "-t", expected_sha).strip()
    except (OSError, subprocess.SubprocessError):
        raise ValueError("exact Store commit unavailable") from None
    if exact != b"commit" or not _git(checkout, "ls-tree", expected_sha, "--", DATA).startswith(b"040000 tree "):
        raise ValueError("exact market-data tree not available at Store commit")
    bucket = f"snapshots/{day[:7]}/{day}/close/"
    with tempfile.TemporaryDirectory(prefix="close-recovery-exact-") as tmp:
        store_root = Path(tmp)
        def read(relative, **options):
            if "expected" in options and (not isinstance(options["expected"], str)
                    or not re.fullmatch(r"[0-9a-f]{40}", options["expected"])):
                raise ValueError("invalid expected Store blob identity")
            raw = _exact_blob(checkout, expected_sha, relative, **options)
            if raw is None:
                return None
            local = store_root / relative
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(raw)
            return json.loads(raw)

        pointer = read(bucket + "latest.json", optional=True)
        if pointer is not None:
            path = pointer["snapshot_path"]
            if not isinstance(path, str) or path == bucket + "latest.json" or not path.startswith(bucket):
                raise ValueError("Close pointer does not select this session snapshot")
            snapshot = read(path, expected=pointer["snapshot_blob_sha"])
            if (snapshot.get("trade_date") != day or snapshot.get("stage") != "close"
                    or snapshot.get("snapshot_id") != pointer["snapshot_id"]
                    or snapshot.get("target_window") != candidate_close_window(day)
                    or not isinstance(snapshot.get("missing"), list)):
                raise ValueError("Close snapshot identity does not match exact session and pointer")
            refs = snapshot.get("data_refs")
            if not isinstance(refs, list) or len(refs) > 256:
                raise ValueError("Close snapshot refs outside preflight budget")
            for ref in refs:
                if not ref["path"].startswith("sessions/"):
                    raise ValueError("Close capture is outside Store session tree")
                read(ref["path"], expected=ref["blob_sha"])
        universe = Path(__file__).resolve().parents[1] / "config" / "collection-universe.json"
        return _live_close_retry_coverage(store_root, day, _live_close_universe(load_collection_universe(universe)))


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
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        p.exit(2, f"preflight unavailable: {type(exc).__name__}\n")
    print(json.dumps(result | {"store_sha": args.store_sha}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
