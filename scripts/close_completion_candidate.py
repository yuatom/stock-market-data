"""Read-only admission evidence for same-session Close completion recovery.

The returned object is not provider permission and not a dispatch grant.
No source branch is executed and no Store files or refs are updated.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping

from scripts import close_recovery_origin as origin
from scripts import close_recovery_claim as claims
from scripts import close_retry_hosted as hosted
from scripts import retained_price_only_slots as git_store

P = origin.P
WORKFLOW_PATH = ".github/workflows/regular-close-after-completion.yml"
WORKFLOW_REF = f"{P.H.COMPUTE}/{WORKFLOW_PATH}@refs/heads/main"


@dataclass(frozen=True)
class ReadyCloseGap:
    trade_date: str
    original_run_id: str
    control_sha: str
    control_blob_sha: str
    compute_pin: str
    store_pin: str
    empty_symbols: tuple[str, ...]


def prepare(env: Mapping, event: Mapping, *, compute_pin, store_pin, now: datetime,
            ancestor, read_control, read_exact_coverage, request) -> ReadyCloseGap | None:
    """Only actual reviewed future cutovers can admit same-ET-day stopped origins."""
    try:
        S = origin.S
        rule = hosted.CUTOVER.fullmatch(env.get("CLOSE_RETRY_CUTOVER", ""))
        S.need(rule is not None and now.utcoffset() is not None
               and all(git_store.oid(v) and v != git_store.ZERO for v in (compute_pin, store_pin))
               and env.get("GITHUB_ACTIONS") == "true"
               and env.get("GITHUB_REPOSITORY") == P.H.COMPUTE
               and env.get("GITHUB_REPOSITORY_ID") == str(P.H.COMPUTE_ID)
               and compute_pin == env.get("GITHUB_SHA") == env.get("GITHUB_WORKFLOW_SHA")
               and env.get("GITHUB_EVENT_NAME") == "workflow_run"
               and env.get("GITHUB_REF") == "refs/heads/main"
               and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW_REF
               and env.get("GITHUB_RUN_ATTEMPT") == "1"
               and claims.RUN.fullmatch(env.get("GITHUB_RUN_ID", ""))
               and event["action"] == "completed"
               and claims.scheduled_close(rule[1])
               and ancestor(rule[2], compute_pin) is True)
        S.need(P._identity(event["repository"], P.H.COMPUTE_ID, label_key="full_name",
                           label=P.H.COMPUTE, fork=False))
        workflow, source = event["workflow"], event["workflow_run"]
        S.need(any(P._identity(workflow, P.CONTROL_WORKFLOW_ID, label_key="name", label=name)
                   for name in P.CONTROL_COMPLETION_NAMES)
               and workflow["path"] == P.H.CALLER
               and type(source["id"]) is int and claims.RUN.fullmatch(str(source["id"]))
               and str(source["id"]) != env["GITHUB_RUN_ID"]
               and type(source["workflow_id"]) is int and source["workflow_id"] == P.CONTROL_WORKFLOW_ID
               and type(source["run_attempt"]) is int and source["run_attempt"] == 1
               and source["event"] == "push" and source["head_branch"] == P.CONTROL_BRANCH
               and source["status"] == "completed" and source["conclusion"] == "failure"
               and git_store.oid(source["head_sha"]) and source["head_sha"] != git_store.ZERO)
        for key in ("repository", "head_repository"):
            S.need(P._identity(source[key], P.H.COMPUTE_ID, label_key="full_name",
                               label=P.H.COMPUTE, fork=False))
        for key in ("actor", "triggering_actor"):
            S.need(P._identity(source[key], P.OWNER_ID, label_key="login", label=P.OWNER_LOGIN))
        target = now.astimezone(claims.ET).date().isoformat()
        S.need(target >= rule[1] and P._utc_stamp(source["created_at"]).astimezone(
            claims.ET).date().isoformat() == target)

        def exact_gap(day):
            S.need(day == target)
            return read_exact_coverage(store_pin, day)

        evidence = origin.resolve(
            str(source["id"]), source["head_sha"], compute_pin, now=now,
            read_control=read_control, read_coverage=exact_gap, request=request,
            require_pre_provider_stop=True,
        )
        if (not evidence or evidence["status"] != "candidate_exact_gap_before_original_vendor"
                or evidence["original_status"] != "stopped_before_provider"
                or evidence["trade_date"] != target):
            return None
        candidate = claims._candidate(evidence | {"store_sha": store_pin}, target, env["GITHUB_RUN_ID"])
        if candidate is None:
            return None
        return ReadyCloseGap(target, candidate["original_run_id"], candidate["control_sha"],
                             candidate["control_blob_sha"], compute_pin, store_pin, candidate["empty_symbols"])
    except Exception:
        return None


def bind_symbols(candidate: ReadyCloseGap, *, current, permit):
    """Limit the existing CAS to the candidate's immutable empty symbol set.

    The caller also passes the same exact Store/current authority inside the
    CAS, never substitutes a permissive switch, and validates a current batch
    before any provider request. A fresh grant lost to a later authority
    change stays consumed but cannot start a request.
    """
    from scripts.close_symbol_attempt import Attempt

    def guarded(*, mode, trade_date, target_symbols):
        try:
            if (mode != "close_retry" or trade_date != candidate.trade_date
                    or type(target_symbols) is not tuple or len(target_symbols) != 1
                    or target_symbols[0] not in candidate.empty_symbols or current() is not True):
                return Attempt.NOT_AUTHORIZED.value
            result = permit(mode=mode, trade_date=trade_date, target_symbols=target_symbols)
            if result == Attempt.NEW_GRANT.value and current() is not True:
                return Attempt.UNKNOWN.value
            return result
        except Exception:
            return Attempt.UNKNOWN.value

    return guarded
