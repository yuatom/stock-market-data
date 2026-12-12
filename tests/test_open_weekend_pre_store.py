from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
NAME = "Reject weekend Open and evening shadow before Store access"


def _steps():
    return yaml.load((ROOT / ".github/workflows/market-data-collector-runtime.yml").read_text(),
                     Loader=yaml.BaseLoader)["jobs"]["collect"]["steps"]


def _clock_step():
    return next((s for s in _steps() if s.get("name") == NAME), None)


@pytest.mark.parametrize("utc", [
    "2026-12-12T07:12:19+00:00", "2026-12-12T07:19:54+00:00",
    "2026-12-12T07:45:03+00:00", "2026-12-12T11:30:33+00:00",
    "2026-12-12T22:15:00+00:00",
])
def test_weekend_runner_stops_before_store(utc, monkeypatch):
    assert _clock_step(), "no existing-job time check before private clone"
    sample = datetime.fromisoformat(utc)

    class Clock(datetime):
        @classmethod
        def now(cls, zone):
            return sample.astimezone(zone)

    import sys
    monkeypatch.setitem(sys.modules, "datetime", SimpleNamespace(datetime=Clock))
    with pytest.raises(SystemExit, match="^SCHEDULED_OPEN_OR_EVENING_SHADOW_WEEKEND$"):
        exec(_clock_step()["run"], {})


@pytest.mark.parametrize("utc", [
    "2026-12-14T14:40:00+00:00", "2026-12-14T14:55:00+00:00",
    "2026-12-14T15:25:00+00:00", "2026-12-14T21:45:00+00:00",
    "2026-12-12T01:00:00+00:00",
])
def test_weekday_passes_through_to_original_resolver(utc, monkeypatch):
    assert _clock_step()
    sample = datetime.fromisoformat(utc)

    class Clock(datetime):
        @classmethod
        def now(cls, zone):
            return sample.astimezone(zone)

    import sys
    monkeypatch.setitem(sys.modules, "datetime", SimpleNamespace(datetime=Clock))
    state = {}
    exec(_clock_step()["run"], state)
    assert "outputs" not in state


def test_exact_workflow_wiring_has_no_secret_or_new_runner_dependency():
    steps = _steps()
    clock = _clock_step()
    assert clock
    assert steps.index(clock) < next(i for i,s in enumerate(steps) if s.get("name") == "Quietly clone private Market Data Store")
    assert steps.index(clock) < next(i for i,s in enumerate(steps) if s.get("id") == "invocation")
    assert set(clock) == {"name", "if", "shell", "run"}
    assert clock["shell"] == "python"
    assert clock["if"] == (
        "github.repository == 'yuatom/stock-market-data' && github.repository_id == '1335059162' && "
        "github.workflow_ref == 'yuatom/stock-market-data/.github/workflows/market-data-collector.yml@refs/heads/main' && "
        "github.ref == 'refs/heads/main' && github.event_name == 'schedule' && "
        "inputs.trigger_kind == 'schedule' && inputs.schedule == github.event.schedule && "
        'contains(fromJSON(\'["40 9 * * 1-5","55 9 * * 1-5","25 10 * * 1-5","45 16 * * 1-5"]\'), github.event.schedule)'
    )
