"""Screen existing New York Close slots and authenticate their UTC aliases."""
from datetime import date, datetime, timezone
import re
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
CLOSE_MINUTES = (6, 21, 36, 51)
LEGACY_CLOSE_SLOTS = {f"{minute} 16 * * 1-5": minute for minute in CLOSE_MINUTES}
UTC_ALIASES = {
    f'{minute} {hour} * * 1-5': (hour, minute)
    for hour in (20, 21) for minute in CLOSE_MINUTES
}


def legacy_close_may_continue(raw: str, observed: datetime) -> bool:
    """Negative-only screen: possible wakes still need the original resolver."""
    minute = LEGACY_CLOSE_SLOTS.get(raw)
    if minute is None or observed.utcoffset() is None:
        return False
    local = observed.astimezone(ET)
    nominal = local.replace(hour=16, minute=minute, second=0, microsecond=0)
    return local.weekday() < 5 and local >= nominal


def close_utc_slot(raw: str, received: datetime) -> str | None:
    """Return the logical cron, only for a separately authenticated UTC wake."""
    parts = UTC_ALIASES.get(raw) if isinstance(raw, str) else None
    if parts is None or not isinstance(received, datetime) or received.utcoffset() is None:
        return None
    local = received.astimezone(ET)
    if local.weekday() >= 5:
        return None
    hour, minute = parts
    nominal = local.replace(hour=16, minute=minute, second=0, microsecond=0).astimezone(timezone.utc)
    if nominal.hour != hour or received.astimezone(timezone.utc) < nominal:
        return None
    return f'{minute} 16 * * 1-5'


def close_utc_cutover_active(day, setting):
    """Aliases always require the incumbent enrolled per-symbol route."""
    from scripts.reviewed_equity_calendar import scheduled_close

    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2})@([a-f0-9]{40})', setting or '')
    try:
        return bool(match and match[2] != '0' * 40 and date.fromisoformat(day) >= date.fromisoformat(match[1])
                    and scheduled_close(match[1]) and scheduled_close(day))
    except (TypeError, ValueError):
        return False


def verify_close_utc_clock(env, *, request=None, now=None):
    """Read an exact public first-attempt receipt; return its current ET date or none."""
    from scripts import ordinary_retained_handoff as hosted
    from scripts.ordinary_eod_schedule_admission import _PublicClockHold, _public_clock_received
    from scripts.retained_price_only_slots import need, oid

    pin = env.get('GITHUB_SHA')
    run = env.get('GITHUB_RUN_ID', '')
    raw = env.get('CLOSE_EVENT_SCHEDULE')
    need(env.get('GITHUB_ACTIONS') == 'true' and env.get('GITHUB_REPOSITORY') == hosted.COMPUTE
         and env.get('GITHUB_REPOSITORY_ID') == str(hosted.COMPUTE_ID)
         and env.get('GITHUB_EVENT_NAME') == 'schedule' and env.get('GITHUB_RUN_ATTEMPT') == '1'
         and env.get('GITHUB_REF') == 'refs/heads/main'
         and env.get('GITHUB_WORKFLOW_REF') == hosted.COMPUTE+'/'+hosted.CALLER+'@refs/heads/main'
         and raw in UTC_ALIASES and oid(pin) and hosted.NUMBER.fullmatch(run))
    clock = now or hosted._clock

    def observe():
        stamp = clock()
        if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
            raise _PublicClockHold("invalid_clock")
        return stamp

    # A qualifying receipt must be no later than observation and on the same
    # New York date. Weekend, inactive alias and pre-slot wakes cannot qualify.
    # This can only rule out a wake; it never grants permission to collect.
    if close_utc_slot(raw, observe()) is None:
        return None
    received = _public_clock_received(run, pin, request or hosted.request_github)
    current = observe()
    et_day = received.astimezone(ET).date()
    if (received <= current and et_day == current.astimezone(ET).date()
            and close_utc_slot(raw, received)
            and close_utc_cutover_active(et_day.isoformat(), env.get('CLOSE_RETRY_CUTOVER'))):
        return et_day.isoformat()
    return None


def main():
    import os
    from pathlib import Path

    raw = os.environ.get("CLOSE_EVENT_SCHEDULE", "")
    if raw in LEGACY_CLOSE_SLOTS:
        try:
            eligible = legacy_close_may_continue(raw, datetime.now(timezone.utc))
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="ascii") as out:
                out.write(f"legacy_eligible={str(eligible).lower()}\n")
            if not eligible:
                print("LEGACY_CLOSE_OUTSIDE_NOMINAL_WINDOW")
            return 0
        except Exception:
            print("LEGACY_CLOSE_CLOCK_UNAVAILABLE")
            return 2

    from scripts.ordinary_eod_schedule_admission import _PublicClockHold

    try:
        day = verify_close_utc_clock(os.environ)
        with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='ascii') as out:
            out.write(f"trade_date={day or ''}\n")
        return 0
    except _PublicClockHold as exc:
        print(f"CLOSE_UTC_PUBLIC_SCHEDULE_UNVERIFIED: {exc}")
        return 2
    except Exception:
        print("CLOSE_UTC_PUBLIC_SCHEDULE_UNVERIFIED")
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
