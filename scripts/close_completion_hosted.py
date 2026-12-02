"""Runner-local exact binding for the existing Close collector and publisher."""
from dataclasses import asdict
from datetime import date, datetime, timedelta, time, timezone
import os
from pathlib import Path
import stat

from scripts import close_completion_candidate as candidate
from scripts.close_recovery_preflight import _coverage_at
from scripts import close_recovery_claim as claims
from scripts import close_retry_hosted as host
from scripts import ordinary_eod_pre_catchup as ordinary
from scripts import retained_price_only_slots as git_store

STATE = "close-completion-exact-v1.json"


def _path(env):
    return Path(env["RUNNER_TEMP"]) / STATE


def prepare_local(env, compute, store, *, now):
    git_store.need(env.get("CLOSE_COMPLETION_RECOVERY_ENABLED") == "true")
    pin = git_store.val(compute, "rev-parse", "HEAD")
    base = git_store.val(store, "rev-parse", "HEAD")
    with open(env["GITHUB_EVENT_PATH"], "rb") as stream:
        raw = stream.read(131073)
    git_store.need(0 < len(raw) <= 131072)
    ready = candidate.prepare(
        env, candidate.P.H._json(raw), compute_pin=pin, store_pin=base, now=now,
        ancestor=lambda x, y: host.exact_ancestor(compute, x, y),
        read_control=lambda sha, path: ordinary._read_control(compute, sha, path),
        read_exact_coverage=lambda sha, day: _coverage_at(store, sha, day),
        request=candidate.P.H.request_github,
    )
    if ready is not None:
        ordinary.write_binding(_path(env), asdict(ready) | {"run_id": env["GITHUB_RUN_ID"]})
    return ready


def load(env, *, now, credit_readback=False):
    git_store.need(env.get("GITHUB_EVENT_NAME") == "workflow_run"
                  and env.get("GITHUB_WORKFLOW_REF") == candidate.WORKFLOW_REF
                  and env.get("GITHUB_REPOSITORY_ID") == "1335059162"
                  and env.get("GITHUB_RUN_ATTEMPT") == "1"
                  and env.get("CLOSE_COMPLETION_RECOVERY_ENABLED") == "true")
    with os.fdopen(os.open(_path(env), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        git_store.need(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                       and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 8192)
        value = git_store.parse(stream.read(8193))
    local = now.astimezone(claims.ET)
    target = local.date().isoformat()
    same_or_credit = (value.get("trade_date") == target or
                      (credit_readback is True and local.time() <= time(0, 15)
                       and value.get("trade_date") == (local.date() - timedelta(days=1)).isoformat()))
    git_store.need(set(value) == set(candidate.ReadyCloseGap.__dataclass_fields__) | {"run_id"}
                   and value.pop("run_id") == env.get("GITHUB_RUN_ID")
                   and same_or_credit
                   and value["compute_pin"] == env.get("GITHUB_SHA") == env.get("GITHUB_WORKFLOW_SHA")
                   and value["store_pin"] == env.get("MARKET_DATA_STORE_INPUT_SHA")
                   and all(git_store.oid(value[key]) and value[key] != git_store.ZERO
                           for key in ("store_pin", "compute_pin", "control_sha", "control_blob_sha"))
                   and claims.RUN.fullmatch(value["original_run_id"])
                   and value["original_run_id"] != env["GITHUB_RUN_ID"])
    symbols = value["empty_symbols"]
    git_store.need(type(symbols) is list and 0 < len(symbols) <= 64
                   and all(type(s) is str and claims.SYMBOL.fullmatch(s) for s in symbols)
                   and symbols == sorted(set(symbols)))
    return candidate.ReadyCloseGap(**(value | {"empty_symbols": tuple(symbols)}))


def window_current(receipt, *, now, current, trade_date, start_et, end_et):
    """The exact event transport must still be in the enrolled trade day/window."""
    from scripts import close_recovery_preflight as preflight
    try:
        scope = preflight.assess(trade_date, now, lambda _: {"full": [], "partial": [], "empty": []})
        return (trade_date == receipt.trade_date == now.astimezone(claims.ET).date().isoformat()
                and scope["target_window"] == {"start": start_et, "end": end_et}
                and current() is True)
    except Exception:
        return False


def budget_only_delta(store, receipt, *, config):
    """Allow one exact monotonic Twelve ledger delta, not a fake data snapshot."""
    import re

    day = receipt.trade_date
    path = f"data/market-data/collector-state/{day[:7]}/{day}-twelve-data-budget.json"
    git_store.need(git_store.val(store, "rev-parse", "HEAD") == receipt.store_pin)
    changes = git_store.val(store, "status", "--porcelain=v1", "--untracked-files=all")
    if not changes:
        return False
    # val strips the leading status-space: both modified and staged-only
    # appearances are still constrained to this one already-authenticated path.
    git_store.need(changes in {"M " + path, "?? " + path})
    target = store / path
    git_store.need(target.is_file() and not any(p.is_symlink() for p in [target,*target.parents] if p == store or store in p.parents))
    blank = {"schema_version": 1, "trade_date": day, "credits": 0, "minutes": {}}
    old = git_store.read(store, receipt.store_pin, path)
    raw = target.read_bytes()
    git_store.need(0 < len(raw) <= 4096 and (old is None or 0 < len(old) <= 4096))
    before = git_store.parse(old) if old is not None else blank
    after = git_store.parse(raw)
    bounds = config["collector"]["budgets"]["twelve_data_basic"]
    per_day, per_minute = int(bounds["hard_credits_per_day"]), int(bounds["hard_credits_per_minute"])
    for data in (before, after):
        git_store.need(type(data) is dict and set(data) == set(blank)
                       and type(data["schema_version"]) is int and data["schema_version"] == 1
                       and data["trade_date"] == day and type(data["credits"]) is int
                       and 0 <= data["credits"] <= per_day
                       and type(data["minutes"]) is dict and len(data["minutes"]) <= 16)
        for key, count in data["minutes"].items():
            timestamp = datetime.strptime(key, "%Y-%m-%dT%H:%MZ")
            git_store.need(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z", key)
                           and timestamp.year >= 2020 and type(count) is int and 1 <= count <= per_minute)
    recorded = before["minutes"]
    merged = recorded | after["minutes"]
    for minute, count in after["minutes"].items():
        if count > recorded.get(minute, 0):
            local = datetime.strptime(minute, "%Y-%m-%dT%H:%MZ").replace(
                tzinfo=timezone.utc).astimezone(claims.ET)
            git_store.need(local.date().isoformat() == day or
                           (local.date() == date.fromisoformat(day) + timedelta(days=1)
                            and local.time() <= time(0, 15)))
    git_store.need(all(after["minutes"].get(minute, 0) >= recorded.get(minute, 0) for minute in after["minutes"])
                   and set(after["minutes"]) == set(sorted(merged)[-16:])
                   and 0 < after["credits"] - before["credits"] <= len(receipt.empty_symbols)
                   and sum(after["minutes"][m] - recorded.get(m, 0) for m in after["minutes"])
                       == after["credits"] - before["credits"])
    return True
