import io
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from scripts import probe_nasdaq_extended as probe


ROOT = Path(__file__).resolve().parents[1]
BOUND_DATE = "2026-12-11"


def run_probe(monkeypatch, tmp_path, times, *, scheduled=True):
    clock_values = iter(datetime.fromisoformat(value) for value in times)

    class Clock:
        @staticmethod
        def now(tz):
            return next(clock_values).astimezone(tz)

    class Response(io.BytesIO):
        status = 200
        headers = {"content-type": "application/json"}

    calls = []

    def transport(request, *, timeout):
        calls.append(request.full_url)
        return Response(b'{"status":{"rCode":200},"data":{}}')

    monkeypatch.setattr(probe, "datetime", Clock)
    monkeypatch.setattr(probe.urllib.request, "urlopen", transport)
    monkeypatch.setattr(probe, "_load_yaml", lambda _: {
        "http": {"timeout_seconds": 1, "user_agent": "test"},
        "nasdaq_extended_hours_probe": {
            "probe_targets": [{"symbol": n, "asset_class": "etf"} for n in ("SPY", "SOXX")],
            "candidate_endpoints": {phase: [
                {"id": phase, "url_template": f"https://example.invalid/{phase}/{{symbol}}"}
            ] for phase in ("premarket", "after_hours")},
        },
    })
    argv = ["probe", "--store-root", str(tmp_path)]
    if scheduled:
        argv.extend(["--scheduled-morning-date", BOUND_DATE])
    monkeypatch.setattr(sys, "argv", argv)
    return probe.main(), calls, list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize("stamp", [
    "2026-12-11T09:30:00-05:00",
    "2026-12-11T04:14:59-05:00",
    "2026-12-14T07:10:00-05:00",
])
def test_wrong_window_or_next_et_date_stops_before_transport(monkeypatch, tmp_path, capsys, stamp):
    result, calls, files = run_probe(monkeypatch, tmp_path, [stamp])
    assert result != 0
    assert not calls and not files
    diagnostic = json.loads(capsys.readouterr().err)
    assert diagnostic == {"status": "scheduled_morning_probe_window_closed", "attempts_started": 0}


def test_crossing_window_between_symbols_does_not_publish_partial_probe(monkeypatch, tmp_path, capsys):
    result, calls, files = run_probe(monkeypatch, tmp_path, [
        "2026-12-11T09:29:58-05:00", "2026-12-11T09:29:59-05:00", "2026-12-11T09:30:00-05:00",
    ])
    assert result != 0
    assert calls == ["https://example.invalid/premarket/SPY"] and not files
    assert json.loads(capsys.readouterr().err)["attempts_started"] == 1


def test_in_window_pins_premarket_and_persists_once(monkeypatch, tmp_path):
    result, calls, files = run_probe(monkeypatch, tmp_path, ["2026-12-11T04:15:00-05:00"] * 3)
    assert result == 0
    assert calls == [f"https://example.invalid/premarket/{s}" for s in ("SPY", "SOXX")]
    assert len(files) == 1
    report = json.loads(files[0].read_text())
    assert report["probe_calendar_date_et"] == BOUND_DATE
    assert report["requested_sessions"] == ["premarket"] and not report["market_fact_authority"]


@pytest.mark.parametrize(("stamp", "phases"), [
    ("2026-12-11T16:45:00-05:00", ["after_hours"]),
    ("2026-12-11T12:00:00-05:00", ["premarket", "after_hours"]),
])
def test_unbound_evening_and_manual_keep_existing_auto_behavior(monkeypatch, tmp_path, stamp, phases):
    result, calls, files = run_probe(monkeypatch, tmp_path, [stamp], scheduled=False)
    assert result == 0
    assert calls == [f"https://example.invalid/{p}/{s}" for p in phases for s in ("SPY", "SOXX")]
    assert len(files) == 1


def test_workflow_binds_only_morning_alias_to_resolved_date():
    workflow = yaml.safe_load((ROOT / ".github/workflows/market-data-collector-runtime.yml").read_text())
    step = next(s for s in workflow["jobs"]["collect"]["steps"] if s.get("name") == "Collect qualified facts into private Store checkout")
    assert step["env"]["SCHEDULED_MORNING_PROBE"] == (
        "${{ inputs.trigger_kind == 'schedule' && inputs.schedule == '10 7 * * 1-5' }}"
    )
    assert """probe_scope=(--session auto)
            if [[ "${SCHEDULED_MORNING_PROBE:-false}" == 'true' ]]; then
              probe_scope=(--scheduled-morning-date "$TRADE_DATE")
            fi""".replace("\n          ", "\n") in step["run"]
    assert '"${probe_scope[@]}"' in step["run"]
