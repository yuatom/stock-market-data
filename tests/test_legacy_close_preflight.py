from datetime import datetime

import pytest


@pytest.mark.parametrize("stamp,cron,eligible", [
    ("2026-12-12T11:09:58+00:00", "21 16 * * 1-5", False),
    ("2026-12-12T22:01:00+00:00", "21 16 * * 1-5", False),
    ("2026-12-11T21:20:59+00:00", "21 16 * * 1-5", False),
    ("2026-12-11T21:21:00+00:00", "21 16 * * 1-5", True),
    ("2026-12-12T01:10:00+00:00", "21 16 * * 1-5", True),
    ("2026-12-12T05:00:00+00:00", "21 16 * * 1-5", False),
    ("2026-07-06T20:51:00+00:00", "51 16 * * 1-5", True),
    ("2026-12-11T22:00:00+00:00", "45 16 * * 1-5", False),
    ("2026-12-11T22:00:00+00:00", "21 21 * * 1-5", False),
])
def test_legacy_clock_is_a_local_negative_screen(stamp, cron, eligible):
    from scripts import close_utc_clock

    assert getattr(close_utc_clock, "legacy_close_may_continue", lambda *_: None)(
        cron, datetime.fromisoformat(stamp)
    ) is eligible


@pytest.mark.parametrize("stamp,result", [
    ("2026-12-12T11:09:58+00:00", "false"),
    ("2026-12-11T21:21:00+00:00", "true"),
])
def test_legacy_cli_never_reads_utc_receipt_or_emits_utc_scope(monkeypatch, tmp_path, stamp, result):
    from scripts import close_utc_clock

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime.fromisoformat(stamp).astimezone(tz)

    def reject_lookup(*_):
        pytest.fail("legacy preflight must not enter the UTC receipt path")

    out = tmp_path / "output"
    monkeypatch.setenv("CLOSE_EVENT_SCHEDULE", "21 16 * * 1-5")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(close_utc_clock, "datetime", Clock)
    monkeypatch.setattr(close_utc_clock, "verify_close_utc_clock", reject_lookup)
    assert close_utc_clock.main() == 0
    assert out.read_text() == f"legacy_eligible={result}\n"


def test_public_caller_uses_legacy_result_and_preserves_utc_date_transport():
    from pathlib import Path
    import yaml

    from scripts import close_utc_clock

    root = Path(__file__).resolve().parents[1]
    caller = yaml.load((root / ".github/workflows/market-data-collector.yml").read_text(), Loader=yaml.BaseLoader)
    jobs = caller["jobs"]
    clock = jobs["close_utc_clock"]
    run = jobs["run"]
    legacy = getattr(close_utc_clock, "LEGACY_CLOSE_SLOTS", None)
    assert legacy == {f"{m} 16 * * 1-5": m for m in (6, 21, 36, 51)}
    assert all(f'"{cron}"' in clock["if"] and f'"{cron}"' in run["if"] for cron in legacy)
    assert '"45 16 * * 1-5"' not in clock["if"]
    assert clock["outputs"]["legacy_eligible"] == "${{ steps.clock.outputs.legacy_eligible }}"
    assert "needs.close_utc_clock.outputs.legacy_eligible == 'true'" in run["if"]
    assert "needs.close_utc_clock.outputs.trade_date != ''" in run["if"]
    assert run["with"]["close_utc_scope_et_date"] == "${{ needs.close_utc_clock.outputs.trade_date || '' }}"
    assert "secrets" not in clock
    assert "secrets." not in str(clock)
    assert "close_utc_clock" in run["needs"]
