"""Bounded published schedules, not proof that a market actually opened."""
from datetime import date, timedelta
import json
from pathlib import Path


def _load(day):
    target = date.fromisoformat(day)
    if target.isoformat() != day:
        raise ValueError("invalid execution date")
    path = Path(__file__).resolve().parents[1] / 'config' / f'us-equity-scheduled-sessions-{target.year}.json'
    def no_duplicate_keys(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("duplicate schedule key")
            result[k] = v
        return result
    value = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=no_duplicate_keys)
    if (type(value['schema_version']) is not int or value['schema_version'] != 1
            or value['year'] != target.year or
            value['scope'] != 'US-listed equities regular session, America/New_York'):
        raise ValueError("invalid US equities schedule")
    if not isinstance(value['sources'], list) or len(set(value['sources'])) != 2:
        raise ValueError("schedule lacks two source references")
    def day_set(rows):
        if type(rows) is not list or not rows or rows != sorted(set(rows)):
            raise ValueError("invalid schedule date list")
        for item in rows:
            d = date.fromisoformat(item)
            if d.year != target.year or d.isoformat() != item or d.weekday() >= 5:
                raise ValueError("invalid schedule date")
        return frozenset(rows)
    closed = day_set(value['scheduled_closed'])
    early = day_set(value['scheduled_early_close'])
    if closed & early:
        raise ValueError("closed day also marked early-close")
    return target, closed, early


def missing_repair_sessions(day):
    """Scheduled dates within the 100-calendar-day lookback, never today's."""
    try:
        target, closed, _ = _load(day)
    except (OSError, ValueError, TypeError, KeyError):
        return frozenset()

    closed_by_year = {target.year: closed}
    sessions = set()
    for offset in range(1, 101):
        prior = target - timedelta(days=offset)
        if prior.weekday() >= 5:
            continue
        candidate = prior.isoformat()
        if prior.year not in closed_by_year:
            try:
                _, prior_closed, _ = _load(candidate)
            except (OSError, ValueError, TypeError, KeyError):
                prior_closed = None  # Never infer an open session for an unknown year.
            closed_by_year[prior.year] = prior_closed
        known_closed = closed_by_year[prior.year]
        if known_closed is not None and candidate not in known_closed:
            sessions.add(candidate)
    return frozenset(sessions)


def scheduled_close(day):
    """Published regular equities close, or None if closed or unavailable."""
    try:
        target, closed, early = _load(day)
        if target.weekday() >= 5 or day in closed:
            return None
        return '13:00' if day in early else '16:00'
    except (OSError, ValueError, TypeError, KeyError):
        return None


def previous_eligible_eod_session(accounting_day):
    """Resolve a previous scheduled session only on a known exchange session.

    This is calendar eligibility, not proof that the venue opened or the
    supplier returned a settled row. A missing yearly authority fails closed.
    """
    try:
        target, closed, _ = _load(accounting_day)
        if target.weekday() >= 5 or accounting_day in closed:
            return None
        for days in range(1, 15):
            day = target - timedelta(days=days)
            if day.weekday() >= 5:
                continue
            _, prior_closed, _ = _load(day.isoformat())
            if day.isoformat() not in prior_closed:
                return day.isoformat()
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return None
