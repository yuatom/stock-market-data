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
        "GITHUB_REPOSITORY": "yuatom/stock-market-data", "GITHUB_REPOSITORY_ID": "1335059162", "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": H.WORKFLOW_REF, "GITHUB_WORKFLOW_SHA": PIN,
        "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_RUN_ID": "123", "CLOSE_RETRY_EVENT_CRON": "21 16 * * 1-5",
        "CLOSE_RETRY_INPUT_CRON": "21 16 * * 1-5", "CLOSE_RETRY_TRIGGER": "schedule",
        "MODE": "close_retry", "TRADE_DATE": DAY,
    }


def test_off_or_non_retry_never_enters_shared_permit():
    env = fixture()
    for patch in ({"CLOSE_RETRY_CUTOVER": ""}, {"MODE": "pre_market"}, {"TRADE_DATE": "2026-11-27"}):
        call = Mock(side_effect=AssertionError)
        assert H.make_permit(env|patch, now=lambda: NOW, compute_head=call, ancestor=call, reserve=call) is None
        call.assert_not_called()


def test_guarded_provider_boundary_calls_private_permit_only_after_exact_validation():
    env = fixture()
    reserve = Mock(return_value="reserved")
    base = dict(now=lambda: NOW, compute_head=lambda: PIN, ancestor=lambda a,b: a == b, reserve=reserve)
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
    assert "&& github.sha) || 'main' }}" in wf


def test_authorized_descendant_does_not_require_repin():
    descendant = "3"*40
    env = fixture() | dict(GITHUB_SHA=descendant, MARKET_DATA_COMPUTE_SHA=descendant,
                           GITHUB_WORKFLOW_SHA=descendant)
    batch = dict(mode="close_retry", trade_date=DAY, target_symbols=("SPY",))
    for observed in (True, False, None):
        reserve = Mock(return_value="reserved")
        ancestor = Mock(return_value=observed)
        check = H.make_permit(env, now=lambda: NOW, compute_head=lambda: descendant,
                              ancestor=ancestor, reserve=reserve)
        assert check(**batch) == ("reserved" if observed is True else "not_authorized")
        ancestor.assert_called_once_with(PIN, descendant)
        assert reserve.call_count == int(observed is True)


def test_git_ancestry_requires_known_commits(tmp_path):
    from subprocess import run, check_output
    def git(*args):
        return check_output(["git","-C",str(tmp_path),*args], text=True).strip()
    run(["git","init","-q",str(tmp_path)],check=True)
    git("config","user.email","test@example.invalid")
    git("config","user.name","Test")
    git("commit","--allow-empty","-qm","cutover")
    cutover = git("rev-parse","HEAD")
    git("commit","--allow-empty","-qm","later main")
    descendant = git("rev-parse","HEAD")
    git("checkout","-q","--orphan","unrelated")
    git("commit","--allow-empty","-qm","unrelated")
    unrelated = git("rev-parse","HEAD")
    assert H.exact_ancestor(tmp_path, cutover, descendant)
    assert not H.exact_ancestor(tmp_path, cutover, unrelated)
    assert not H.exact_ancestor(tmp_path, "f"*40, descendant)


def test_private_half_rechecks_exact_store_even_after_acked_claim(monkeypatch, tmp_path):
    monkeypatch.setattr(H, "ROOT", tmp_path / "compute")
    for key, val in fixture().items():
        monkeypatch.setenv(key, val)
    monkeypatch.setenv("CLOSE_RETRY_EXACT_BATCH",
                       '{"mode":"close_retry","trade_date":"2026-11-30","target_symbols":["SPY"]}')
    monkeypatch.setattr(H, "datetime", Mock(now=Mock(return_value=NOW)))
    monkeypatch.setattr(H.git_store, "val", lambda root, *_: PIN if root == H.ROOT else STORE)
    monkeypatch.setattr(H, "exact_ancestor", lambda *_: True)
    remote = Mock(side_effect=[STORE, "3"*40])
    monkeypatch.setattr(H.git_store, "remote", remote)
    def claim_with_mocked_io(_repo, **values):
        assert values["authority"]() is True
        assert values["authority"]() is False
        return "unverified"
    monkeypatch.setattr(H.claim, "reserve_existing_retry", claim_with_mocked_io)
    assert H._private_permit() == 2
    assert remote.call_count == 2


def test_hosted_parent_withholds_token_and_readback_is_not_a_grant(monkeypatch):
    from types import SimpleNamespace
    import collect_market_data
    for key, val in fixture().items():
        monkeypatch.setenv(key, val)
    monkeypatch.setenv("MARKET_DATA_STORE_TOKEN", "fake-offline-token")
    monkeypatch.setattr(H, "datetime", Mock(now=Mock(return_value=NOW)))
    monkeypatch.setattr(H.git_store, "val", lambda *_: PIN)
    monkeypatch.setattr(H, "exact_ancestor", lambda *_: True)
    def subprocess_permit(args, **kwargs):
        assert "run-close-symbol-permit" in args
        assert kwargs["env"]["MARKET_DATA_STORE_TOKEN"] == "fake-offline-token"
        assert kwargs["capture_output"]
        return SimpleNamespace(returncode=0, stdout=b"existing\n")
    monkeypatch.setattr(H.subprocess, "run", subprocess_permit)
    def collector(_argv, *, close_symbol_permit):
        import os
        assert "MARKET_DATA_STORE_TOKEN" not in os.environ
        assert close_symbol_permit(mode="close_retry", trade_date=DAY, target_symbols=("SPY",)) == "existing"
        return 0
    monkeypatch.setattr(collect_market_data, "cli", collector)
    assert H.main([]) == 0


def test_schedule_baseline_can_claim_under_same_symbol_owner():
    env = fixture() | dict(MODE="close", CLOSE_RETRY_EVENT_CRON="6 16 * * 1-5",
                           CLOSE_RETRY_INPUT_CRON="6 16 * * 1-5")
    reserve = Mock(return_value="reserved")
    make = dict(now=lambda: NOW, compute_head=lambda: PIN, ancestor=lambda *_: True, reserve=reserve)
    assert H.make_permit(env, **make)(mode="close", trade_date=DAY, target_symbols=("SPY",)) == "reserved"
    assert H.make_permit(env|{"CLOSE_RETRY_CUTOVER": ""}, **make) is None
    assert H.make_permit(env|{"GITHUB_EVENT_NAME": "workflow_dispatch"}, **make)(
        mode="close", trade_date=DAY, target_symbols=("SPY",)) == "not_authorized"
    reserve.assert_called_once_with(mode="close", trade_date=DAY, target_symbols=("SPY",))


def test_exact_public_control_and_owner_manual_close_routes():
    base = fixture() | dict(MODE="close", GITHUB_ACTOR_ID="10399225", GITHUB_ACTOR="yuatom",
                            GITHUB_REPOSITORY_ID="1335059162", CLOSE_RETRY_TRIGGERING_ACTOR="yuatom",
                            CLOSE_RETRY_EVENT_CRON="", CLOSE_RETRY_INPUT_CRON="")
    control = "4"*40
    dispatch = base | dict(GITHUB_EVENT_NAME="workflow_dispatch", CLOSE_RETRY_TRIGGER="workflow_dispatch")
    push = base | dict(GITHUB_EVENT_NAME="push", CLOSE_RETRY_TRIGGER="push",
                       GITHUB_REF="refs/heads/collector-requests", GITHUB_WORKFLOW_REF=H.CONTROL_WORKFLOW_REF,
                       GITHUB_WORKFLOW_SHA=control, GITHUB_SHA=control, CLOSE_RETRY_CONTROL_REF=control,
                       CLOSE_RETRY_CONTROL_BRANCH="collector-requests")
    for env in (dispatch, push):
        make = dict(now=lambda: NOW, compute_head=lambda: PIN, ancestor=lambda *_: True, reserve=Mock(return_value="reserved"))
        assert H.make_permit(env, **make)(mode="close", trade_date=DAY, target_symbols=("SPY",)) == "reserved"
        rejected = H.make_permit(env|{"GITHUB_ACTOR_ID": "12"}, **make)
        assert rejected(mode="close", trade_date=DAY, target_symbols=("SPY",)) == "not_authorized"
        make["reserve"].assert_called_once()


def test_authorized_utc_close_retry_still_needs_same_exact_symbol_claim():
    env = fixture()
    raw = "21 21 * * 1-5"
    env |= {"CLOSE_RETRY_EVENT_CRON":raw, "CLOSE_RETRY_INPUT_CRON":raw, "CLOSE_UTC_SCOPE_ET_DATE":DAY}
    reserve = Mock(return_value="reserved")
    base = dict(now=lambda: NOW, compute_head=lambda: PIN, ancestor=lambda a,b: a == b, reserve=reserve)
    batch = dict(mode="close_retry", trade_date=DAY, target_symbols=("SPY",))
    assert H.make_permit(env, **base)(**batch) == "reserved"
    reserve.assert_called_once_with(**batch)
    for changes in ({"CLOSE_RETRY_INPUT_CRON":"21 16 * * 1-5"},
                    {"GITHUB_WORKFLOW_REF":"not-the-authenticated-schedule"},
                    {"CLOSE_RETRY_INPUT_CRON":"21 20 * * 1-5", "CLOSE_RETRY_EVENT_CRON":"21 20 * * 1-5"}):
        reserve.reset_mock()
        assert H.make_permit(env | changes, **base)(**batch) == "not_authorized"
        reserve.assert_not_called()


def test_utc_alias_does_not_fall_through_to_legacy_unfenced_pre_cutover_collection():
    raw = "21 21 * * 1-5"
    active = fixture() | {"CLOSE_RETRY_EVENT_CRON":raw, "CLOSE_RETRY_INPUT_CRON":raw,
                          "CLOSE_UTC_SCOPE_ET_DATE":DAY}
    reserve = Mock(side_effect=AssertionError("must not reserve or dispatch"))
    batch = dict(mode="close_retry", trade_date=DAY, target_symbols=("SPY",))
    base = dict(now=lambda: NOW, compute_head=lambda: PIN, ancestor=lambda a,b: a == b,
                reserve=reserve)
    for cutoff in ("", "invalid", "2026-12-02@"+PIN):
        guard = H.make_permit(active|{"CLOSE_RETRY_CUTOVER":cutoff}, **base)
        assert guard is not None and guard(**batch) == "not_authorized"
    reserve.assert_not_called()
    assert H.make_permit(fixture()|{"CLOSE_RETRY_CUTOVER":"2026-12-02@"+PIN}, **base) is None
