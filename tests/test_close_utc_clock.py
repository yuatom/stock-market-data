from datetime import datetime

import pytest

from scripts.close_utc_clock import close_utc_slot


@pytest.mark.parametrize("raw,stamp,slot", [
    ("6 21 * * 1-5", "2026-12-02T21:06:03+00:00", "6 16 * * 1-5"),
    ("21 21 * * 1-5", "2026-12-02T21:24:03+00:00", "21 16 * * 1-5"),
    ("36 21 * * 1-5", "2026-12-02T21:39:03+00:00", "36 16 * * 1-5"),
    ("51 21 * * 1-5", "2026-12-02T21:53:03+00:00", "51 16 * * 1-5"),
    ("6 20 * * 1-5", "2026-07-06T20:06:03+00:00", "6 16 * * 1-5"),
    ("51 20 * * 1-5", "2026-03-09T20:52:03+00:00", "51 16 * * 1-5"),
    ("6 21 * * 1-5", "2026-11-02T21:06:03+00:00", "6 16 * * 1-5"),
    ("6 20 * * 1-5", "2026-12-02T21:06:03+00:00", None),
    ("6 21 * * 1-5", "2026-07-06T21:06:03+00:00", None),
    ("6 21 * * 1-5", "2026-12-02T16:38:16+00:00", None),
    ("6 21 * * 1-5", "2026-12-03T01:06:03+00:00", "6 16 * * 1-5"),
    ("6 20 * * 1-5", "2026-07-07T00:21:03+00:00", "6 16 * * 1-5"),
    ("6 21 * * 1-5", "2026-12-03T05:00:00+00:00", None),
    ("6 20 * * 1-5", "2026-07-07T04:00:00+00:00", None),
    ("6 21 * * 1-5", "2026-12-05T21:06:03+00:00", None),
    ("45 21 * * 1-5", "2026-12-02T21:48:03+00:00", None),
    ("6 16 * * 1-5", "2026-12-02T21:06:03+00:00", None),
])
def test_only_exact_active_utc_transport_maps_to_logical_close(raw, stamp, slot):
    assert close_utc_slot(raw, datetime.fromisoformat(stamp)) == slot


def test_close_utc_workflow_gate_keeps_daily_and_close_shared_claims():
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[1]
    caller = yaml.load((root / ".github/workflows/market-data-collector.yml").read_text(), Loader=yaml.BaseLoader)
    runtime = yaml.load((root / ".github/workflows/market-data-collector-runtime.yml").read_text(), Loader=yaml.BaseLoader)
    schedules = {s["cron"]: s.get("timezone") for s in caller["on"]["schedule"]}
    assert {f"{m} {h} * * 1-5" for m in (6, 21, 36, 51) for h in (20, 21)} <= {
        cron for cron, zone in schedules.items() if zone == "Etc/UTC"}
    assert "close_utc_clock" in caller["jobs"]["run"]["needs"]
    assert "secrets." not in str(caller["jobs"]["close_utc_clock"])
    assert "needs.close_utc_clock.outputs.trade_date" in caller["jobs"]["run"]["with"]["close_utc_scope_et_date"]
    assert "close_utc_scope_et_date" in runtime["on"]["workflow_call"]["inputs"]
    assert "CLOSE_RETRY_CUTOVER" in runtime["jobs"]["collect"]["if"]
    assert runtime["concurrency"]["group"] == "market-data-collector"


def test_public_clock_only_uses_authenticated_current_attempt(monkeypatch):
    import json
    from scripts.close_utc_clock import verify_close_utc_clock
    from scripts.retained_price_only_slots import Hold
    repo = 'yuatom/stock-market-data'
    flow = '.github/workflows/market-data-collector.yml'
    pin = 'a' * 40
    env = dict(GITHUB_ACTIONS='true', GITHUB_REPOSITORY=repo, GITHUB_REPOSITORY_ID='1335059162',
               GITHUB_EVENT_NAME='schedule', GITHUB_RUN_ATTEMPT='1', GITHUB_REF='refs/heads/main',
               GITHUB_WORKFLOW_REF=f'{repo}/{flow}@refs/heads/main', GITHUB_SHA=pin,
               GITHUB_RUN_ID='12', CLOSE_EVENT_SCHEDULE='6 21 * * 1-5', CLOSE_RETRY_CUTOVER='2026-12-02@'+pin)
    doc = dict(id=12, run_attempt=1, event='schedule', head_branch='main', head_sha=pin, path=flow,
               repository=dict(id=1335059162, full_name=repo), created_at='2026-12-02T21:06:05Z')
    def request(method, path):
        assert method == 'GET' and path.endswith('/actions/runs/12/attempts/1')
        return 200, json.dumps(doc).encode()
    now=lambda: datetime.fromisoformat('2026-12-02T21:08:00+00:00')
    assert verify_close_utc_clock(env, request=request, now=now) == '2026-12-02'
    assert verify_close_utc_clock(env|{'CLOSE_EVENT_SCHEDULE':'6 20 * * 1-5'}, request=request, now=now) is None
    assert verify_close_utc_clock(env, request=request,
        now=lambda: datetime.fromisoformat('2026-12-03T21:08:00+00:00')) is None
    assert verify_close_utc_clock(env|{'CLOSE_RETRY_CUTOVER':'2026-12-03@'+pin}, request=request, now=now) is None
    doc['head_sha'] = 'b' * 40
    with pytest.raises(Hold):
        verify_close_utc_clock(env, request=request, now=now)


@pytest.fixture
def public_close_environment():
    return dict(GITHUB_ACTIONS='true', GITHUB_REPOSITORY='yuatom/stock-market-data',
                GITHUB_REPOSITORY_ID='1335059162', GITHUB_EVENT_NAME='schedule',
                GITHUB_RUN_ATTEMPT='1', GITHUB_REF='refs/heads/main', GITHUB_SHA='a' * 40,
                GITHUB_WORKFLOW_REF='yuatom/stock-market-data/.github/workflows/market-data-collector.yml@refs/heads/main',
                GITHUB_RUN_ID='48964658316', CLOSE_EVENT_SCHEDULE='36 20 * * 1-5',
                CLOSE_RETRY_CUTOVER='2026-12-02@'+'a' * 40)


@pytest.mark.parametrize("stamp,cron", [
    ("2026-12-12T10:43:30.4836+00:00", "36 20 * * 1-5"),
    ("2026-12-11T22:00:00+00:00", "36 20 * * 1-5"),
    ("2026-12-11T21:35:59+00:00", "36 21 * * 1-5"),
])
def test_known_ineligible_close_never_reads_run_receipt(public_close_environment, stamp, cron):
    from scripts.close_utc_clock import verify_close_utc_clock

    def request(*_):
        pytest.fail("ineligible close wake attempted a receipt lookup")

    assert verify_close_utc_clock(public_close_environment | {"CLOSE_EVENT_SCHEDULE": cron},
                                 request=request, now=lambda: datetime.fromisoformat(stamp)) is None


def test_active_close_after_utc_rollover_still_requires_same_et_receipt(public_close_environment):
    import json
    from scripts.close_utc_clock import verify_close_utc_clock

    env = public_close_environment | {"CLOSE_EVENT_SCHEDULE": "36 21 * * 1-5"}
    doc = dict(id=48964658316, run_attempt=1, event="schedule", head_branch="main",
               head_sha=env["GITHUB_SHA"], path=".github/workflows/market-data-collector.yml",
               repository=dict(id=1335059162, full_name=env["GITHUB_REPOSITORY"]),
               created_at="2026-12-11T21:36:05Z")
    hits = []

    def request(method, path):
        hits.append((method, path.rsplit("/", 5)[-5:]))
        return 200, json.dumps(doc).encode()

    assert verify_close_utc_clock(env, request=request,
                                 now=lambda: datetime.fromisoformat("2026-12-12T01:16:00+00:00")) == "2026-12-11"
    assert hits == [("GET", ["actions", "runs", "48964658316", "attempts", "1"])]


@pytest.mark.parametrize("status,reason", [
    (403, "http_denied"), (429, "http_rate_limited"), (500, "http_unavailable"),
])
def test_possible_close_reports_bounded_failure_without_eligibility(
        monkeypatch, tmp_path, capsys, public_close_environment, status, reason):
    from scripts import close_utc_clock
    from scripts import ordinary_retained_handoff as hosted

    target = tmp_path / "output"
    env = public_close_environment | {"GITHUB_OUTPUT": str(target), "CLOSE_EVENT_SCHEDULE": "36 21 * * 1-5"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(hosted, "_clock", lambda: datetime.fromisoformat("2026-12-11T22:16:00+00:00"))
    monkeypatch.setattr(hosted, "request_github", lambda *_: (status, b"private diagnostic payload"))
    assert close_utc_clock.main() == 2
    assert capsys.readouterr().out.strip() == f"CLOSE_UTC_PUBLIC_SCHEDULE_UNVERIFIED: {reason}"
    assert not target.exists()
