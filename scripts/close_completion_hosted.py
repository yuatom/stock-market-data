"""Runner-local exact binding for the existing Close collector and publisher."""
from dataclasses import asdict
from datetime import datetime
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


def load(env, *, now):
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
    git_store.need(set(value) == set(candidate.ReadyCloseGap.__dataclass_fields__) | {"run_id"}
                   and value.pop("run_id") == env.get("GITHUB_RUN_ID")
                   and value["trade_date"] == now.astimezone(claims.ET).date().isoformat()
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
