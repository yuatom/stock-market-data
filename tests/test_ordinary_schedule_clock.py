from datetime import datetime

import pytest

from scripts.ordinary_schedule_clock import is_active_ordinary_utc_alias


@pytest.mark.parametrize("cron,created_at,expected", [
    ("5 12 * * 1-5", "2026-12-03T12:05:00+00:00", True),
    ("5 11 * * 1-5", "2026-12-03T12:10:00+00:00", False),
    ("5 11 * * 1-5", "2026-07-06T11:05:00+00:00", True),
    ("5 12 * * 1-5", "2026-07-06T12:15:00+00:00", False),
    ("5 12 * * 1-5", "2026-03-06T12:09:00+00:00", True),
    ("5 11 * * 1-5", "2026-03-09T11:13:00+00:00", True),
    ("5 11 * * 1-5", "2026-10-30T11:05:00+00:00", True),
    ("5 12 * * 1-5", "2026-11-02T12:11:00+00:00", True),
    ("5 12 * * 1-5", "2026-12-03T10:23:31+00:00", False),
    ("5 12 * * 1-5", "2026-12-03T03:30:00+00:00", False),
    ("5 12 * * 1-5", "2026-12-05T12:06:00+00:00", False),
    ("5 7 * * 1-5", "2026-12-03T12:06:00+00:00", False),
])
def test_exact_alias_matches_active_ny_offset_only(cron, created_at, expected):
    assert is_active_ordinary_utc_alias(cron, datetime.fromisoformat(created_at)) is expected


def test_offsetless_input_is_not_an_observation():
    assert not is_active_ordinary_utc_alias("5 12 * * 1-5", datetime(2026, 12, 3, 12, 6))


def test_public_alias_schedule_has_separate_read_only_clock_job_before_collector():
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[1]
    doc = yaml.load((root / ".github/workflows/market-data-collector.yml").read_text(), Loader=yaml.BaseLoader)
    schedules = {s["cron"]: s.get("timezone") for s in doc["on"]["schedule"]}
    assert schedules["5 11 * * 1-5"] == "Etc/UTC"
    assert schedules["5 12 * * 1-5"] == "Etc/UTC"
    assert schedules["5 7 * * 1-5"] == "America/New_York"
    clock = doc["jobs"]["ordinary_utc_clock"]
    assert "secrets." not in str(clock)
    assert "ordinary_utc_clock" in doc["jobs"]["run"]["needs"]
    assert "needs.ordinary_utc_clock.outputs.eligible == 'true'" in doc["jobs"]["run"]["if"]
    native = doc["jobs"]["native_daily_basis"]
    assert "ordinary_eod_budget_durable == 'true'" in native["if"]


def test_legacy_schedule_requires_public_clock_without_requiring_alias_opt_in():
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[1]
    doc = yaml.load((root / ".github/workflows/market-data-collector.yml").read_text(), Loader=yaml.BaseLoader)
    clock, run = (doc["jobs"][name] for name in ("ordinary_utc_clock", "run"))
    assert ("(github.event.schedule == '5 7 * * 1-5' || "
            "(vars.ORDINARY_EOD_OCCURRENCE_ENABLED == 'true' &&") in clock["if"]
    assert "github.event.schedule != '5 7 * * 1-5'" in run["if"]
    assert "github.event.schedule == '5 7 * * 1-5'" in run["if"]
    assert "needs.ordinary_utc_clock.outputs.eligible == 'true'" in run["if"]
    assert not any("secrets" in str(step) for step in clock["steps"])
    step = next(step for step in clock["steps"] if step.get("id") == "clock")
    assert step["run"].endswith("--verify-schedule-clock")
