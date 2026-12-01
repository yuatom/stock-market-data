"""Production-shaped one-use reservation on a real isolated Git remote."""
from datetime import datetime
import subprocess
from unittest.mock import Mock

import pytest

from scripts import close_recovery_claim as C
from scripts import private_writer_single_request as W

NOW = datetime.fromisoformat("2026-12-01T05:12:41-05:00")


def candidate(day="2026-11-30", run="123"):
    return dict(trade_date=day, transaction_id="close-original", original_run_id=run,
                control_sha="a"*40, control_blob_sha="b"*40, store_sha="c"*40,
                original_status="stopped_before_provider",
                status="candidate_exact_gap_before_original_vendor",
                dispatch_authorized=False,
                coverage=dict(trade_date=day, status="exact_date_empty_symbol_gap",
                              empty_symbols=["SPY"], dispatch_authorized=False))


def pair(tmp_path):
    origin = tmp_path/"origin"
    subprocess.run(["git","init","--bare","-q",str(origin)], check=True)
    repos=[tmp_path/name for name in ("one","two")]
    for target in repos:
        subprocess.run(["git","clone","-q",str(origin),str(target)],check=True,capture_output=True)
    return origin,repos


def claim(repo, data, **kwargs):
    return C.reserve(repo, **(dict(trade_date=data["trade_date"], hosted_run_id="456",
                          run_attempt="1", clock=lambda:NOW, authority=lambda:True,
                          fresh=lambda:data, existing_retry_excluded=lambda:True)|kwargs))


def refs(repo):
    return subprocess.check_output(["git","-C",str(repo),"for-each-ref","--format=%(refname)"],text=True).splitlines()


def test_two_callers_and_new_original_id_compete_on_one_session(tmp_path):
    origin, (a,b) = pair(tmp_path)
    assert claim(a,candidate())=="reserved"
    assert claim(b,candidate(run="125"),hosted_run_id="457")=="existing"
    assert len(refs(origin))==1 and refs(origin)[0].startswith(W.CLAIM_PREFIX)


def test_unverified_or_present_data_never_reserves(tmp_path):
    origin, (a,_) = pair(tmp_path)
    evidence=candidate()
    for change in (dict(status="already_complete"),dict(dispatch_authorized=True),dict(store_sha=None)):
        assert claim(a,evidence|change)!="reserved"
    assert claim(a,evidence,authority=lambda:False)!="reserved"
    assert claim(a,evidence,run_attempt="2")!="reserved"
    assert claim(a,candidate(day="2026-12-01"))!="reserved"
    assert not refs(origin)


def test_acked_claim_cannot_dispatch_after_live_store_changes(tmp_path):
    origin, (a,b) = pair(tmp_path)
    d=candidate()
    feed=Mock(side_effect=[d,d,d,d|{"store_sha":"d"*40}])
    assert claim(a,d,fresh=feed)=="unverified"
    assert claim(b,d,hosted_run_id="457")=="existing"
    assert len(refs(origin))==1


def test_authority_revoked_before_reservation_never_reads_store(tmp_path):
    origin, (a,_) = pair(tmp_path)
    check=Mock(side_effect=AssertionError("Store read must not happen"))
    assert claim(a,candidate(),fresh=check,authority=lambda:False)=="not_authorized"
    check.assert_not_called()
    assert not refs(origin)


def test_timeout_after_actual_ref_create_never_releases_second_attempt(tmp_path, monkeypatch):
    origin, (a,b) = pair(tmp_path)
    original = C.store.git
    def lose_ack(repo, *args, **kwargs):
        result = original(repo, *args, **kwargs)
        if args[0] == "push":
            raise TimeoutError("synthetic lost response after remote write")
        return result
    with monkeypatch.context() as mock:
        mock.setattr(C.store, "git", lose_ack)
        assert claim(a,candidate())=="unverified"
    assert len(refs(origin))==1
    assert claim(b,candidate(),hosted_run_id="457")=="existing"


def test_missing_legacy_retry_exclusion_blocks_before_store_read(tmp_path):
    origin, (a, _) = pair(tmp_path)
    check = Mock(side_effect=AssertionError("Store read must not happen"))
    assert C.reserve(a, trade_date="2026-11-30", hosted_run_id="456",
                     run_attempt="1", clock=lambda: NOW, authority=lambda: True,
                     fresh=check) == "not_authorized"
    check.assert_not_called()
    assert not refs(origin)


def test_uncertain_legacy_retry_state_cannot_authorize(tmp_path):
    origin, (a, _) = pair(tmp_path)
    check = Mock(side_effect=AssertionError("Store read must not happen"))
    for proof in (lambda: False, lambda: None, lambda: 1):
        assert claim(a, candidate(), fresh=check, existing_retry_excluded=proof) == "not_authorized"
    check.assert_not_called()
    assert not refs(origin)

def test_exclusion_that_changes_after_ack_never_releases_recovery(tmp_path):
    origin, (a, b) = pair(tmp_path)
    proof = Mock(side_effect=[True, True, True, False])
    assert claim(a, candidate(), existing_retry_excluded=proof) == "unverified"
    assert len(refs(origin)) == 1
    assert claim(b, candidate(), hosted_run_id="457") == "existing"


@pytest.mark.parametrize("target,observed,expected", [
    ("2026-11-27", "2026-11-27T19:00:00-05:00", "not_authorized"),
    ("2026-11-27", "2026-11-28T02:00:00Z", "not_authorized"),  # still Friday in NY
    ("2026-11-27", "2026-11-28T05:00:00Z", "reserved"),  # Saturday in NY
    ("2026-11-27", "2026-11-29T01:00:00-05:00", "reserved"),
    ("2026-11-27", "2026-11-30T06:00:00-05:00", "not_authorized"),
    ("2026-11-26", "2026-11-27T06:00:00-05:00", "not_authorized"),  # Thanksgiving
    ("2026-11-28", "2026-11-29T06:00:00-05:00", "not_authorized"),  # Saturday target
])
def test_existing_calendar_scope_is_prior_one_or_two_et_calendar_days(tmp_path, target, observed, expected):
    origin, (a, _) = pair(tmp_path)
    assert claim(a, candidate(day=target), clock=lambda: datetime.fromisoformat(observed)) == expected
    assert bool(refs(origin)) == (expected == "reserved")


def test_legacy_retry_and_automatic_recovery_share_exact_ref_in_both_orders(tmp_path):
    for mode in ("close_retry", "close_final"):
        for automatic_first in (True, False):
            directory = tmp_path / f"{mode}-{automatic_first}"
            directory.mkdir()
            origin, (a, b) = pair(directory)
            def legacy():
                return C.reserve_existing_retry(
                    b, mode=mode, trade_date="2026-11-30", hosted_run_id="457",
                    run_attempt="1", target_symbols=("SPY",), authority=lambda: True,
                )
            first, second = (lambda: claim(a, candidate()), legacy) if automatic_first else (
                legacy, lambda: claim(a, candidate())
            )
            assert first() == "reserved"
            assert second() == "existing"
            assert len(refs(origin)) == 1
