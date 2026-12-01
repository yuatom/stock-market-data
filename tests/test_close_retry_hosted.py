from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

from scripts import close_retry_hosted as H

DAY = "2026-11-30"
NOW = datetime.fromisoformat(DAY+"T16:25:00-05:00")
PIN = "1"*40
STORE = "2"*40


def fixture():
    return {
        "CLOSE_RETRY_CUTOVER": DAY+"@"+PIN, "GITHUB_SHA": PIN,
        "MARKET_DATA_COMPUTE_SHA": PIN, "MARKET_DATA_STORE_INPUT_SHA": STORE,
        "GITHUB_REPOSITORY": "yuatom/stock-market-data", "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": H.WORKFLOW_REF, "GITHUB_WORKFLOW_SHA": PIN,
        "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_RUN_ID": "123", "CLOSE_RETRY_EVENT_CRON": "21 16 * * 1-5",
        "CLOSE_RETRY_INPUT_CRON": "21 16 * * 1-5", "CLOSE_RETRY_TRIGGER": "schedule",
        "MODE": "close_retry", "TRADE_DATE": DAY,
    }


def test_off_or_non_retry_never_enters_shared_permit():
    env = fixture()
    for patch in ({"CLOSE_RETRY_CUTOVER": ""}, {"MODE": "close"}, {"TRADE_DATE": "2026-11-27"}):
        call = Mock(side_effect=AssertionError)
        assert H.make_permit(env|patch, now=lambda: NOW, compute_head=call, reserve=call) is None
        call.assert_not_called()


def test_guarded_provider_boundary_calls_private_permit_only_after_exact_validation():
    env = fixture()
    reserve = Mock(return_value="reserved")
    base = dict(now=lambda: NOW, compute_head=lambda: PIN, reserve=reserve)
    batch = dict(mode="close_retry", trade_date=DAY, target_symbols=("SPY",))
    assert H.make_permit(env, **base)(**batch) == "reserved"
    reserve.assert_called_once_with(**batch)
    for patch in ({"GITHUB_RUN_ATTEMPT": "2"}, {"GITHUB_EVENT_NAME": "workflow_dispatch"},
                  {"GITHUB_WORKFLOW_SHA": STORE}, {"GITHUB_SHA": STORE},
                  {"CLOSE_RETRY_EVENT_CRON": "51 16 * * 1-5"},
                  {"CLOSE_RETRY_CUTOVER": "invalid"}, {"MARKET_DATA_STORE_INPUT_SHA": ""}):
        reserve.reset_mock()
        assert H.make_permit(env|patch, **base)(**batch) == "not_authorized"
        reserve.assert_not_called()


def test_actual_runtime_workflow_carries_fixed_owner_context_and_keeps_legacy_path():
    wf = Path(".github/workflows/market-data-collector-runtime.yml").read_text()
    assert "CLOSE_RETRY_CUTOVER: ${{ vars.CLOSE_RETRY_CUTOVER }}" in wf
    assert 'collector_entry=scripts/collect_market_data.py' in wf
    assert 'collector_entry=scripts/close_retry_hosted.py' in wf
    assert '${{ (steps.invocation.outputs.mode' in wf


def test_private_half_rechecks_exact_store_even_after_acked_claim(monkeypatch, tmp_path):
    monkeypatch.setattr(H, "ROOT", tmp_path / "compute")
    for key, val in fixture().items():
        monkeypatch.setenv(key, val)
    monkeypatch.setenv("CLOSE_RETRY_EXACT_BATCH",
                       '{"mode":"close_retry","trade_date":"2026-11-30","target_symbols":["SPY"]}')
    monkeypatch.setattr(H, "datetime", Mock(now=Mock(return_value=NOW)))
    monkeypatch.setattr(H.git_store, "val", lambda root, *_: PIN if root == H.ROOT else STORE)
    remote = Mock(side_effect=[STORE, "3"*40])
    monkeypatch.setattr(H.git_store, "remote", remote)
    def claim_with_mocked_io(_repo, **values):
        assert values["authority"]() is True
        assert values["authority"]() is False
        return "unverified"
    monkeypatch.setattr(H.claim, "reserve_existing_retry", claim_with_mocked_io)
    assert H._private_permit() == 2
    assert remote.call_count == 2
