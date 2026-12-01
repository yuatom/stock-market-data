"""At most one automated Close recovery reservation per verified session.

Not a public workflow entrypoint. The hosted caller must separately prove
allowed workflow identity, exact current Store, an active policy, the
existing provider/write contract, and exclusion of competing retry attempts. This never dispatches a job or writes main.
"""
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo

from scripts import private_writer_single_request as writer
from scripts import retained_price_only_slots as store
from scripts.reviewed_equity_calendar import scheduled_close

ROUTE = "close-recovery-occurrence"
ET = ZoneInfo("America/New_York")
RUN = re.compile(r"[1-9][0-9]{0,19}")
IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,14}")


def _candidate(evidence, trade_date, hosted_run_id):
    if not isinstance(evidence, dict):
        return None
    gap = evidence.get("coverage")
    if not isinstance(gap, dict):
        return None
    symbols = gap.get("empty_symbols")
    src = evidence.get("original_run_id")
    tx = evidence.get("transaction_id")
    if not (evidence.get("trade_date") == gap.get("trade_date") == trade_date
            and evidence.get("dispatch_authorized") is False and gap.get("dispatch_authorized") is False
            and evidence.get("original_status") == "stopped_before_provider"
            and evidence.get("status") == "candidate_exact_gap_before_original_vendor"
            and gap.get("status") == "exact_date_empty_symbol_gap"
            and isinstance(src, str) and RUN.fullmatch(src) and src != hosted_run_id
            and isinstance(tx, str) and IDENTITY.fullmatch(tx)
            and all(store.oid(evidence.get(k)) and evidence[k] != store.ZERO
                    for k in ("control_sha", "control_blob_sha", "store_sha"))
            and isinstance(symbols, list) and 0 < len(symbols) <= 64
            and all(isinstance(s, str) and SYMBOL.fullmatch(s) for s in symbols)
            and symbols == sorted(set(symbols))):
        return None
    return dict(trade_date=trade_date, transaction_id=tx, original_run_id=src,
                control_sha=evidence["control_sha"], control_blob_sha=evidence["control_blob_sha"],
                store_sha=evidence["store_sha"], empty_symbols=tuple(symbols))


def reserve_existing_retry(repo, *, mode, trade_date, hosted_run_id, run_attempt,
                           target_symbols, authority):
    """Share the automatic recovery ref from a hosted, guarded legacy retry.

    Call only at the provider boundary, after all target/config validation.
    Authority owns the exact workflow, attempt and cutover; an ordinary CLI
    invocation does not gain this authority. An indeterminate or competing
    claim is not a grant, even if no snapshot was subsequently written.
    """
    try:
        if (mode not in {"close_retry", "close_final"} or run_attempt != "1"
                or not isinstance(hosted_run_id, str) or not RUN.fullmatch(hosted_run_id)
                or not scheduled_close(trade_date)
                or not isinstance(target_symbols, (list, tuple)) or not 0 < len(target_symbols) <= 64
                or not all(isinstance(s, str) and SYMBOL.fullmatch(s) for s in target_symbols)
                or list(target_symbols) != sorted(set(target_symbols))):
            return "not_authorized"
        payload = dict(mode=mode, trade_date=trade_date, empty_symbols=target_symbols)
        result = writer._reserve(repo, route=ROUTE, request_day=trade_date, request_id="regular-close",
            payload_sha=store.blob(store.encode(payload)), run_id=hosted_run_id, authority=authority,
            allowed_routes=frozenset({ROUTE}))
        if result == "reserved" and authority() is not True:
            return "unverified"
        return result
    except Exception:
        return "unverified"


def reserve(repo, *, trade_date, hosted_run_id, run_attempt, clock, authority, fresh,
            existing_retry_excluded=None):
    """Return reserved only on a new, positively ACKed write and unchanged proof.

    A failed/unknown ACK is terminal for this wrapper even if a later read shows
    its ref. A rejected post-ACK recheck deliberately leaves the reservation
    intact. Never turn an existing reservation into provider access.

    The hosted caller must hold the existing collector concurrency group and
    freshly prove that earlier same-session close_retry/close_final attempts did
    not reach a provider, and that all competing paths share or honor this
    reservation before any subsequent provider call. A retained gap or an
    absent diagnostic is not this proof. No hosted route supplies it yet.
    """
    try:
        if run_attempt != "1" or not isinstance(hosted_run_id, str) or not RUN.fullmatch(hosted_run_id):
            return "not_authorized"
        if not scheduled_close(trade_date):
            return "not_authorized"
        target = date.fromisoformat(trade_date)

        def eligible():
            now = clock()
            return (isinstance(now, datetime) and now.utcoffset() is not None
                    and 1 <= (now.astimezone(ET).date() - target).days <= 2
                    and authority() is True
                    and callable(existing_retry_excluded)
                    and existing_retry_excluded() is True)

        if not eligible():
            return "not_authorized"
        initial = _candidate(fresh(), trade_date, hosted_run_id)
        if initial is None:
            return "not_authorized"

        def unchanged():
            return eligible() and _candidate(fresh(), trade_date, hosted_run_id) == initial

        decision = writer._reserve(repo, route=ROUTE, request_day=trade_date, request_id="regular-close",
            payload_sha=store.blob(store.encode(initial)), run_id=hosted_run_id, authority=unchanged,
            allowed_routes=frozenset({ROUTE}))
        if decision == "reserved" and not unchanged():
            return "unverified"
        return decision
    except Exception:
        return "unverified"
