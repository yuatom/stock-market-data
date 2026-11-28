"""Cash-equity collection and metric window from the pinned exchange calendar."""
from datetime import date
from reviewed_equity_calendar import _load


def candidate_close_window(day):
    """Use the date’s pinned year and only explicitly listed early closes.

    Report-calendar admission and task fire times are owned outside this
    proposed collector/proof window change.
    """
    d = date.fromisoformat(day)
    if d.isoformat() != day:
        raise ValueError("non-canonical session date")
    # Preserve historical pre-calendar proof behavior; current/future years
    # must not silently turn an unavailable schedule into a regular window.
    if d.year >= 2026:
        _, _, early = _load(day)
        if day in early:
            return {"start":"12:45", "end":"13:00"}
    return {"start":"15:45", "end":"16:00"}
