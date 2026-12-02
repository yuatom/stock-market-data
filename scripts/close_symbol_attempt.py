"""Offline Close attempt primitive. No hosted caller or migration authority.

A fresh, positive create ACK admits one symbol's existing primary/fallback
flow. A Store snapshot describes data, not attempts. An existing marker
means fenced (not that a provider saw a request). A failed/ambiguous ACK
cannot be upgraded by this caller. No read/modify of Store main occurs.
"""
from enum import Enum

from scripts import close_recovery_claim as occurrence
from scripts import private_writer_single_request as writer
from scripts import retained_price_only_slots as git_store
from scripts.reviewed_equity_calendar import scheduled_close

ROUTE = "close-symbol-attempt"


class Attempt(Enum):
    NEW_GRANT = "reserved"
    PREVIOUSLY_FENCED = "existing"
    NOT_AUTHORIZED = "not_authorized"
    UNKNOWN = "unverified"


def reserve(repo, *, trade_date, symbol, run_id, authority):
    """Atomically fence a symbol's entire regular Close window across routes.

    The immutable key is session/symbol, independent of provider and window
    label spelling. The digest binds the selected calendar close, preventing
    a changed calendar from silently blessing evidence across cutovers. The
    trusted caller must prove that all competing same-session paths use this
    fence and that no legacy attempt escaped it; Store gaps alone cannot be
    that proof. Never remove a marker after partial publication or release
    it because a supplier returned no data.
    """
    try:
        if not (isinstance(symbol, str) and occurrence.SYMBOL.fullmatch(symbol)
                and isinstance(run_id, str) and occurrence.RUN.fullmatch(run_id)):
            return Attempt.NOT_AUTHORIZED
        calendar_close = scheduled_close(trade_date)
        if not calendar_close:
            return Attempt.NOT_AUTHORIZED
        record = dict(trade_date=trade_date, symbol=symbol, calendar_close=calendar_close)
        result = Attempt(writer._reserve(
            repo, route=ROUTE, request_day=trade_date, request_id=symbol,
            payload_sha=git_store.blob(git_store.encode(record)), run_id=run_id,
            authority=authority, allowed_routes=frozenset({ROUTE}),
        ))
        if result is Attempt.NEW_GRANT and authority() is not True:
            return Attempt.UNKNOWN
        return result
    except Exception:
        return Attempt.UNKNOWN
