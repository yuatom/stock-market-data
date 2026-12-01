"""Shared ordinary EOD election in two separate clients of a local-only Store."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from unittest.mock import patch

import pytest

from scripts import private_writer_single_request as W
from scripts import retained_price_only_slots as S


NOW = datetime.fromisoformat('2026-11-30T12:35:00+00:00')
DAY = '2026-11-30'


def make_test_repos(tmp_path):
    origin, first, second = (tmp_path / path for path in ('origin.git', 'first', 'second'))
    for p in (origin, first, second):
        p.mkdir()
    S.val(origin, 'init', '-q', '--bare', '-b', 'main')
    for client in (first, second):
        S.val(client, 'init', '-qb', 'main')
        S.val(client, 'remote', 'add', 'origin', str(origin))
    S.val(first, 'commit', '--allow-empty', '-qm', 'synthetic Store root')
    S.val(first, 'push', '-q', 'origin', 'main')
    return origin, first, second


@pytest.fixture
def repos(tmp_path):
    return make_test_repos(tmp_path)

def claim(repo, source, **overrides):
    fn = getattr(W, 'reserve_ordinary_eod_occurrence', None)
    assert fn is not None, 'the ordinary EOD entrances require an occurrence CAS'
    return fn(repo, **(dict(
        source=source, accounting_day=DAY, run_id='123' if source == 'schedule' else '456',
        run_attempt='1', payload_sha=('a' if source == 'schedule' else 'b') * 40,
        clock=lambda: NOW, authority=lambda: True,
    ) | overrides))


def refs(origin):
    return S.val(origin, 'for-each-ref', '--format=%(refname) %(objectname)').splitlines()


@pytest.mark.parametrize('earlier,later',[('schedule','pre_sibling'),('pre_sibling','schedule')])
def test_either_owner_wins_same_holiday_weekend_target(repos, earlier, later):
    origin, first, second = repos
    before = refs(origin)
    assert claim(first, earlier) == 'reserved'
    assert claim(second, later) == 'existing'
    assert claim(first, earlier) == 'existing'
    added, = set(refs(origin)) - set(before)
    ref, oid = added.split()
    assert ref.startswith(W.CLAIM_PREFIX)
    proof = S.parse(S.read(origin, oid, 'request.json'))
    assert proof['identity'] == dict(route='ordinary-eod-occurrence', request_day=DAY,
                                     request_id='previous-session')
    assert proof['ordinary_occurrence'] == dict(entrypoint=earlier, target_session='2026-11-27')
    assert proof['run_id'] == ('123' if earlier == 'schedule' else '456')
    assert 'completion' not in proof and len(refs(origin)) == 2


def test_race_both_clients_see_absent_exactly_one_is_permitted(repos):
    origin, first, second = repos
    before = refs(origin)
    barrier = Barrier(2)
    def entry(repo, source):
        checks = 0
        def authority():
            nonlocal checks
            checks += 1
            if checks == 2:
                barrier.wait(timeout=12)  # both read absent and built distinct candidate objects
            return True
        return claim(repo, source, authority=authority)
    with ThreadPoolExecutor(2) as pool:
        outcomes = [pool.submit(entry, first, 'schedule'), pool.submit(entry, second, 'pre_sibling')]
        assert sorted(f.result(timeout=20) for f in outcomes) == ['reserved','unverified']
    assert len(set(refs(origin)) - set(before)) == 1


def test_lost_first_ack_never_allows_second_attempt(repos):
    origin, first, second = repos
    actual_git = S.git
    def drop_ack(repo, *args, **kwargs):
        result = actual_git(repo, *args, **kwargs)
        if args[0] == 'push':
            raise OSError('synthetic lost acknowledgement after actual local write')
        return result
    with patch.object(S, 'git', side_effect=drop_ack):
        assert claim(first, 'schedule') == 'unverified'
    assert claim(second, 'pre_sibling') == 'existing'
    assert claim(first, 'schedule') == 'existing'
    assert len(refs(origin)) == 2


def test_unsupported_late_or_untrusted_callers_do_not_touch_refs(repos):
    origin, first, second = repos
    before = refs(origin)
    def at(stamp):
        return lambda: datetime.fromisoformat(stamp)
    assert claim(first, 'not-premarket') == 'not_authorized'
    assert claim(first, 'schedule', run_attempt='2') == 'not_authorized'
    assert claim(first, 'schedule', clock=at('2026-11-30T12:04:59+00:00')) == 'not_authorized'
    assert claim(first, 'schedule', clock=at('2026-12-01T00:30:00+00:00')) == 'reserved'
    # 00:30Z is still Nov30 ET; a late event crossing actual ET midnight cannot steal Dec1.
    assert claim(second, 'pre_sibling', clock=at('2026-12-01T05:00:00+00:00')) == 'not_authorized'
    assert claim(second, 'pre_sibling', accounting_day='2026-11-26',
                 clock=at('2026-11-26T12:35:00+00:00')) == 'not_authorized'
    assert claim(second, 'schedule', accounting_day='2030-01-02',
                 clock=at('2030-01-02T12:35:00+00:00')) == 'not_authorized'
    assert claim(second, 'pre_sibling', clock=at('2026-11-30T12:35:00')) == 'not_authorized'
    assert claim(second, 'pre_sibling', authority=lambda: False) == 'not_authorized'
    assert len(set(refs(origin)) - set(before)) == 1


def test_authority_and_day_rechecked_before_ref_creation(repos):
    origin, first, second = repos
    before = refs(origin)
    offsets = iter([NOW, NOW, datetime.fromisoformat('2026-12-01T05:01:00+00:00')])
    assert claim(first, 'schedule', clock=lambda: next(offsets)) == 'unverified'
    assert refs(origin) == before
    assert W.reserve(first, route='ordinary-eod-occurrence', request_day=DAY,
                      request_id='previous-session-2026-11-27', payload_sha='a'*40,
                      run_id='123', authority=lambda: True) == 'unverified'
    assert refs(origin) == before
    assert claim(second, 'pre_sibling') == 'reserved'


def test_calendar_release_drift_cannot_allow_second_owner_for_same_day(repos):
    origin, first, second = repos
    assert claim(first, 'schedule') == 'reserved'
    sealed = refs(origin)
    with patch.object(W, 'previous_eligible_eod_session', return_value='2026-11-25'):
        assert claim(second, 'pre_sibling') == 'existing'
    assert refs(origin) == sealed


def test_rollover_during_ack_keeps_claim_but_does_not_admit_provider_work(repos):
    origin, first, second = repos
    before = refs(origin)
    offsets = iter([NOW, NOW, NOW, datetime.fromisoformat('2026-12-01T05:01:00+00:00')])
    assert claim(first, 'schedule', clock=lambda: next(offsets)) == 'unverified'
    assert len(set(refs(origin)) - set(before)) == 1
    assert claim(second, 'pre_sibling') == 'existing'
