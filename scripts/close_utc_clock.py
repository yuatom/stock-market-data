"""Bound UTC transport for the existing New York regular-close slots."""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
CLOSE_MINUTES = (6, 21, 36, 51)
UTC_ALIASES = {
    f'{minute} {hour} * * 1-5': (hour, minute)
    for hour in (20, 21) for minute in CLOSE_MINUTES
}


def close_utc_slot(raw: str, received: datetime) -> str | None:
    """Return the logical cron, only for a separately authenticated UTC wake."""
    parts = UTC_ALIASES.get(raw) if isinstance(raw, str) else None
    if parts is None or not isinstance(received, datetime) or received.utcoffset() is None:
        return None
    observed = received.astimezone(timezone.utc)
    if observed.weekday() >= 5:
        return None
    hour, minute = parts
    nominal = observed.replace(hour=hour, minute=minute, second=0, microsecond=0)
    local = nominal.astimezone(ET)
    if observed < nominal or local.date() != observed.date() or local.time() != time(16, minute):
        return None
    return f'{minute} 16 * * 1-5'


def verify_close_utc_clock(env, *, request=None, now=None):
    """Read an exact public first-attempt receipt; return its current ET date or none."""
    from scripts import ordinary_retained_handoff as hosted
    from scripts.ordinary_eod_schedule_admission import _run_received_at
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
    received = _run_received_at(run, pin, request or hosted.request_github, require_callee=False)
    current = (now or hosted._clock)()
    et_day = received.astimezone(ET).date()
    if (received <= current and et_day == current.astimezone(ET).date()
            and close_utc_slot(raw, received)):
        return et_day.isoformat()
    return None


def main():
    import os
    from pathlib import Path
    try:
        day = verify_close_utc_clock(os.environ)
        with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='ascii') as out:
            out.write(f"trade_date={day or ''}\n")
        return 0
    except Exception:
        print("CLOSE_UTC_PUBLIC_SCHEDULE_UNVERIFIED")
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
