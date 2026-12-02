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
from scripts.close_utc_clock import UTC_ALIASES, close_utc_cutover_active, close_utc_slot
from scripts import retained_price_only_slots as git_store
from scripts.reviewed_equity_calendar import scheduled_close

WORKFLOW_REF = "yuatom/stock-market-data/.github/workflows/market-data-collector.yml@refs/heads/main"
CONTROL_WORKFLOW_REF = "yuatom/stock-market-data/.github/workflows/market-data-collector.yml@refs/heads/collector-requests"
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


def pre_cutover_maintenance(target, setting):
    """Overlap guard only; this predicate does not grant maintenance access."""
    match = CUTOVER.fullmatch(setting)
    try:
        return bool(match and scheduled_close(match[1])
                    and date.fromisoformat(target) < date.fromisoformat(match[1]))
    except (TypeError, ValueError):
        return False


def _public_identity(env, mode, current, *, observed=None):
    event = env.get("GITHUB_EVENT_NAME")
    if not (env.get("GITHUB_REPOSITORY") == "yuatom/stock-market-data"
            and env.get("GITHUB_REPOSITORY_ID") == "1335059162"
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and claim.RUN.fullmatch(env.get("GITHUB_RUN_ID", ""))
            and event == env.get("CLOSE_RETRY_TRIGGER")):
        return False
    ref = env.get("GITHUB_REF")
    workflow = env.get("GITHUB_WORKFLOW_REF")
    cron = env.get("CLOSE_RETRY_EVENT_CRON")
    input_cron = env.get("CLOSE_RETRY_INPUT_CRON")
    event_pin = env.get("GITHUB_SHA")
    workflow_pin = env.get("GITHUB_WORKFLOW_SHA")
    control_pin = env.get("CLOSE_RETRY_CONTROL_REF")
    control_branch = env.get("CLOSE_RETRY_CONTROL_BRANCH")
    if event == "schedule":
        if cron in UTC_ALIASES and (observed is None or observed.astimezone(claim.ET).date().isoformat() != env.get('CLOSE_UTC_SCOPE_ET_DATE')):
            return False
        logical = close_utc_slot(cron, observed) if cron in UTC_ALIASES else cron
        return (ref == "refs/heads/main" and workflow == WORKFLOW_REF and logical in SCHEDULES[mode]
                and cron == input_cron and event_pin == workflow_pin == current
                and not (control_pin or control_branch))
    if (env.get("GITHUB_ACTOR_ID") != "10399225" or env.get("GITHUB_ACTOR") != "yuatom"
            or env.get("CLOSE_RETRY_TRIGGERING_ACTOR") != "yuatom" or cron or input_cron):
        return False
    if event == "workflow_dispatch":
        return (ref == "refs/heads/main" and workflow == WORKFLOW_REF
                and event_pin == workflow_pin == current and not (control_pin or control_branch))
    # The existing resolver authenticates the exact control checkout and
    # request's Close mode, current ET date, and resolved Compute SHA first.
    return (event == "push" and mode == "close" and ref == "refs/heads/collector-requests"
            and workflow == CONTROL_WORKFLOW_REF and control_branch == "collector-requests"
            and git_store.oid(control_pin) and control_pin != git_store.ZERO
            and control_pin == event_pin == workflow_pin)


def make_permit(env, *, now, compute_head, ancestor, reserve):
    mode, target = env.get("MODE"), env.get("TRADE_DATE")
    setting = env.get("CLOSE_RETRY_CUTOVER", "")
    # Returning None chooses legacy unfenced collection. An extra UTC wake
    # must never enter that old path under any cutover configuration.
    if (env.get("CLOSE_RETRY_EVENT_CRON") in UTC_ALIASES or env.get("CLOSE_RETRY_INPUT_CRON") in UTC_ALIASES) and (
        mode not in SCHEDULES or not close_utc_cutover_active(target, setting)
    ):
        return lambda **_: "not_authorized"
    if not setting or mode not in SCHEDULES:
        return None
    match = CUTOVER.fullmatch(setting)
    if pre_cutover_maintenance(target, setting):
        return None

    def permit(*, mode, trade_date, target_symbols):
        try:
            actual = now()
            current = env.get("MARKET_DATA_COMPUTE_SHA")
            if (not match or not scheduled_close(match[1]) or not scheduled_close(trade_date)
                    or mode != env.get("MODE") or trade_date != target or trade_date < match[1]
                    or actual.utcoffset() is None or actual.astimezone(claim.ET).date().isoformat() != trade_date
                    or not git_store.oid(current) or current == git_store.ZERO
                    or current != compute_head() or not _public_identity(env, mode, current, observed=actual)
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
        if env.get("GITHUB_EVENT_NAME") == "push" and git_store.val(
            ROOT.parent / "control", "rev-parse", "HEAD"
        ) != env.get("CLOSE_RETRY_CONTROL_REF"):
            return False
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

    if symbol_scope and env.get("CLOSE_RETRY_TRIGGER") == "close_completion":
        from scripts.close_completion_hosted import load
        from scripts.close_completion_candidate import bind_symbols
        receipt = load(env, now=datetime.now(claim.ET))
        def current():
            return load(env, now=datetime.now(claim.ET)) == receipt and authority()
        permit = bind_symbols(receipt, current=current, permit=reserve)
        print(permit(mode=request["mode"], trade_date=request["trade_date"],
                     target_symbols=tuple(request["target_symbols"])))
        return 0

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

    if env.get("CLOSE_RETRY_TRIGGER") == "close_completion":
        from scripts.close_completion_hosted import load, window_current
        from scripts.close_completion_candidate import bind_symbols
        receipt = load(env, now=datetime.now(claim.ET))
        def current():
            return (load(env, now=datetime.now(claim.ET)) == receipt
                    and git_store.val(ROOT, "rev-parse", "HEAD") == receipt.compute_pin
                    and git_store.val(ROOT.parent / "store", "rev-parse", "HEAD") == receipt.store_pin)
        def current_transport(**scope):
            if current() is not True:
                return False
            # Sample the local trade clock after reading receipt/repo identity.
            return window_current(receipt, now=datetime.now(claim.ET), current=lambda: True, **scope)
        return cli(argv, close_symbol_permit=bind_symbols(receipt, current=current, permit=reserve),
                   close_symbol_limit=receipt.empty_symbols, close_transport_current=current_transport)

    permit = make_permit(env, now=lambda: datetime.now(claim.ET),
                         compute_head=lambda: git_store.val(ROOT, "rev-parse", "HEAD"),
                         ancestor=lambda anchor, current: exact_ancestor(ROOT, anchor, current),
                         reserve=reserve)
    return cli(argv, close_symbol_permit=permit)


if __name__ == "__main__":
    raise SystemExit(main())
