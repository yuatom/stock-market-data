"""Default-off hosted adapter for the existing regular Close retry pair."""
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import close_recovery_claim as claim
from scripts import close_symbol_attempt as symbol_claim
from scripts import private_writer_single_request as writer
from scripts import retained_price_only_slots as git_store
from scripts.reviewed_equity_calendar import scheduled_close

WORKFLOW_REF = "yuatom/stock-market-data/.github/workflows/market-data-collector.yml@refs/heads/main"
SCHEDULES = {"close": {"6 16 * * 1-5"},
             "close_retry": {"21 16 * * 1-5", "36 16 * * 1-5"},
             "close_final": {"51 16 * * 1-5"}}
CUTOVER = re.compile(r"(\d{4}-\d{2}-\d{2})@([a-f0-9]{40})")


def exact_ancestor(repo, anchor, event_pin):
    if not all(git_store.oid(v) and v != git_store.ZERO for v in (anchor, event_pin)):
        return False
    try:
        if any(git_store.val(repo, "cat-file", "-t", v) != "commit" for v in (anchor, event_pin)):
            return False
        return git_store.git(repo, "merge-base", "--is-ancestor", anchor, event_pin,
                             allow_fail=True).returncode == 0
    except Exception:
        return False


def make_permit(env, *, now, compute_head, ancestor, reserve):
    mode, target = env.get("MODE"), env.get("TRADE_DATE")
    setting = env.get("CLOSE_RETRY_CUTOVER", "")
    if not setting or mode not in SCHEDULES:
        return None
    # On-demand Close continues on its existing owner route. Enrollment
    # needs a separate witness excluding it until that owner is upgraded.
    if mode == "close" and env.get("GITHUB_EVENT_NAME") != "schedule":
        return None
    match = CUTOVER.fullmatch(setting)
    try:
        if match and scheduled_close(match[1]) and date.fromisoformat(target) < date.fromisoformat(match[1]):
            return None
    except (TypeError, ValueError):
        pass

    def permit(*, mode, trade_date, target_symbols):
        try:
            actual = now()
            cron = env.get("CLOSE_RETRY_EVENT_CRON")
            current = env.get("GITHUB_SHA")
            if (not match or not scheduled_close(match[1]) or not scheduled_close(trade_date)
                    or mode != env.get("MODE") or trade_date != target or trade_date < match[1]
                    or actual.utcoffset() is None or actual.astimezone(claim.ET).date().isoformat() != trade_date
                    or env.get("GITHUB_REPOSITORY") != "yuatom/stock-market-data"
                    or env.get("GITHUB_REF") != "refs/heads/main"
                    or env.get("GITHUB_WORKFLOW_REF") != WORKFLOW_REF
                    or env.get("GITHUB_EVENT_NAME") != env.get("CLOSE_RETRY_TRIGGER") or env.get("GITHUB_EVENT_NAME") != "schedule"
                    or env.get("GITHUB_RUN_ATTEMPT") != "1"
                    or not claim.RUN.fullmatch(env.get("GITHUB_RUN_ID", ""))
                    or cron not in SCHEDULES[mode] or cron != env.get("CLOSE_RETRY_INPUT_CRON")
                    or not git_store.oid(current) or current == git_store.ZERO
                    or not (current == env.get("GITHUB_WORKFLOW_SHA")
                            == env.get("MARKET_DATA_COMPUTE_SHA") == compute_head())
                    or ancestor(match[2], current) is not True
                    or not git_store.oid(env.get("MARKET_DATA_STORE_INPUT_SHA"))
                    or env["MARKET_DATA_STORE_INPUT_SHA"] == git_store.ZERO):
                return "not_authorized"
            return reserve(mode=mode, trade_date=trade_date, target_symbols=target_symbols)
        except Exception:
            return "unverified"

    return permit


def _private_permit(*, symbol_scope=False):
    """Private Git only; invoked via the existing quiet Git envelope."""
    env = os.environ
    repo = ROOT.parent / "store"
    pin = env["MARKET_DATA_STORE_INPUT_SHA"]
    request = json.loads(env["CLOSE_RETRY_EXACT_BATCH"])

    def authority():
        if symbol_scope:
            # Do not infer an earlier whole-batch claim was disjoint.
            old = writer._request_ref(claim.ROUTE, env["TRADE_DATE"], "regular-close", {claim.ROUTE})
            if git_store.remote(repo, old) is not None:
                return False
        return (git_store.val(ROOT, "rev-parse", "HEAD") == env["MARKET_DATA_COMPUTE_SHA"]
                and git_store.val(repo, "rev-parse", "HEAD") == pin
                and git_store.remote(repo, "refs/heads/main") == pin
                and datetime.now(claim.ET).date().isoformat() == env["TRADE_DATE"])

    def reserve(**batch):
        if symbol_scope:
            symbols = batch["target_symbols"]
            if type(symbols) not in (list, tuple) or len(symbols) != 1:
                return symbol_claim.Attempt.NOT_AUTHORIZED.value
            return symbol_claim.reserve(
                repo, trade_date=batch["trade_date"], symbol=symbols[0],
                run_id=env["GITHUB_RUN_ID"], authority=authority,
            ).value
        return claim.reserve_existing_retry(
            repo, hosted_run_id=env["GITHUB_RUN_ID"], run_attempt=env["GITHUB_RUN_ATTEMPT"],
            authority=authority, **batch
        )

    permit = make_permit(env, now=lambda: datetime.now(claim.ET),
                         compute_head=lambda: git_store.val(ROOT, "rev-parse", "HEAD"),
                         ancestor=lambda anchor, current: exact_ancestor(ROOT, anchor, current),
                         reserve=reserve)
    result = permit(**request) if permit is not None else "not_authorized"
    if symbol_scope:
        print(result)
        return 0
    return 0 if result == "reserved" else 2


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["--private-close-symbol-permit"]:
        return _private_permit(symbol_scope=True)
    from collect_market_data import cli

    # Provider code must not inherit the private Store token.
    token = os.environ.pop("MARKET_DATA_STORE_TOKEN", "")
    env = dict(os.environ)

    def reserve(**batch):
        child_env = env | {"CLOSE_RETRY_EXACT_BATCH": json.dumps(batch), "MARKET_DATA_STORE_TOKEN": token}
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/quiet_private_store.py"), "run-close-symbol-permit",
             "--repo", str(ROOT.parent / "store")],
            env=child_env, capture_output=True, timeout=100,
        )
        return (proc.stdout.decode("ascii").strip() if proc.returncode == 0 and
                proc.stdout in {b"reserved\n", b"existing\n", b"not_authorized\n", b"unverified\n"} else "unverified")

    permit = make_permit(env, now=lambda: datetime.now(claim.ET),
                         compute_head=lambda: git_store.val(ROOT, "rev-parse", "HEAD"),
                         ancestor=lambda anchor, current: exact_ancestor(ROOT, anchor, current),
                         reserve=reserve)
    return cli(argv, close_symbol_permit=permit)


if __name__ == "__main__":
    raise SystemExit(main())
