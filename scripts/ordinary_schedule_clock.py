"""Classify the fixed UTC transport for the original 07:05 New York daily slot."""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

LEGACY_ORDINARY_CRON = "5 7 * * 1-5"
_UTC_HOURS = {"5 11 * * 1-5": 11, "5 12 * * 1-5": 12}
_NEW_YORK = ZoneInfo("America/New_York")


def is_ordinary_cron(cron: str) -> bool:
    return isinstance(cron, str) and (cron == LEGACY_ORDINARY_CRON or cron in _UTC_HOURS)


def is_active_ordinary_utc_alias(cron: str, received: datetime) -> bool:
    """Use only a separately authenticated run's received timestamp here.

    This predicate establishes neither run identity, exchange trading session,
    request authority nor store/budget eligibility. Existing admission owns those.
    """
    hour = _UTC_HOURS.get(cron) if isinstance(cron, str) else None
    if hour is None or not isinstance(received, datetime) or received.utcoffset() is None:
        return False
    observed = received.astimezone(timezone.utc)
    if observed.weekday() >= 5:
        return False
    nominal = observed.replace(hour=hour, minute=5, second=0, microsecond=0)
    local_nominal = nominal.astimezone(_NEW_YORK)
    return (observed >= nominal and local_nominal.date() == observed.date()
            and local_nominal.time() == time(7, 5))
