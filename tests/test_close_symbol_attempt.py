from scripts import close_symbol_attempt as S
from test_close_recovery_claim import pair, refs

DAY = "2026-11-30"


def attempt(repo, symbol, run="99", authority=lambda: True):
    return S.reserve(repo, trade_date=DAY, symbol=symbol, run_id=run, authority=authority)


def test_disjoint_continuation_and_consumed_overlap(tmp_path):
    remote, (first, second) = pair(tmp_path)
    assert attempt(first, "SPY") is S.Attempt.NEW_GRANT
    assert attempt(second, "SPY", "100") is S.Attempt.PREVIOUSLY_FENCED
    assert attempt(second, "SOXX", "100") is S.Attempt.NEW_GRANT
    assert len(refs(remote)) == 2


def test_unknown_ack_still_blocks_same_symbol_not_others(tmp_path, monkeypatch):
    remote, (first, second) = pair(tmp_path)
    real_git = S.writer.git_store.git
    def lose_ack(*args, **kwargs):
        value = real_git(*args, **kwargs)
        if args[1] == "push":
            raise TimeoutError("lost acknowledgement")
        return value
    with monkeypatch.context() as m:
        m.setattr(S.writer.git_store, "git", lose_ack)
        assert attempt(first, "SPY") is S.Attempt.UNKNOWN
    assert attempt(second, "SPY", "100") is S.Attempt.PREVIOUSLY_FENCED
    assert attempt(second, "SOXX", "100") is S.Attempt.NEW_GRANT
    assert len(refs(remote)) == 2


def test_not_authorized_does_not_consume_fence(tmp_path):
    remote, (first, second) = pair(tmp_path)
    assert attempt(first, "SPY", authority=lambda: False) is S.Attempt.NOT_AUTHORIZED
    assert not refs(remote)
    assert attempt(second, "SPY") is S.Attempt.NEW_GRANT


def test_concurrent_overlapping_attempt_granted_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    remote, (first, second) = pair(tmp_path)
    barrier = Barrier(2)
    def contender(repo, run):
        barrier.wait(timeout=5)
        return attempt(repo, "SPY", run)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(contender, repo, run) for repo, run in ((first, "99"), (second, "100"))]
        decisions = [work.result() for work in futures]
    assert decisions.count(S.Attempt.NEW_GRANT) == 1
    assert len(refs(remote)) == 1


def test_revocation_after_create_is_unknown_and_marker_stays(tmp_path):
    remote, (first, second) = pair(tmp_path)
    answers = iter([True, True, False])
    assert attempt(first, "SPY", authority=lambda: next(answers)) is S.Attempt.UNKNOWN
    assert attempt(second, "SPY") is S.Attempt.PREVIOUSLY_FENCED
    assert len(refs(remote)) == 1
