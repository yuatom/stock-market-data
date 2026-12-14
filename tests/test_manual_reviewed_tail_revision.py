"""Offline exercise of the same manual qualification used before publication."""
import copy
import json

import pytest

from test_historical_tail_backfill import bar, module
import admit_market_data_baseline as admission

DAYS = ['2026-12-04', '2026-12-07', '2026-12-08',
        '2026-12-09', '2026-12-10', '2026-12-11']


@pytest.mark.parametrize('symbol', ['XLP', 'XLRE'])
@pytest.mark.parametrize('case', ['bounded', 'missing_identity', 'wrong_venue',
    'changed_close', 'second_revision', 'large_change', 'missing_day', 'unapproved'])
def test_reviewed_manual_tail_preserves_every_old_row(symbol, case):
    m = module()
    h = admission.load_helpers()
    old = list(map(bar, ['2026-12-01', '2026-12-02', '2026-12-03']))
    records = copy.deepcopy(old) + list(map(bar, DAYS))
    records[2].update(high=12.005, low=8.995, volume=105.0)
    if case == 'changed_close':
        records[2]['close'] = 11.005
    if case == 'second_revision':
        records[1]['high'] = 12.005
    if case == 'large_change':
        records[2]['high'] = 12.04
    if case == 'missing_day':
        del records[4]
    item = dict(symbol=symbol, existing=copy.deepcopy(old), target_records=3,
                effective=None, old_index={'lineage_segments': []},
                allow_reviewed_tail_revision=case != 'unapproved')
    fetched = h.collectors._NormalizedDailyRows(records,
        verified_identity=None if case in ('missing_identity', 'wrong_venue') else
            {'symbol': symbol, 'mic_code': 'ARCX', 'type': 'ETF', 'documented_default_adjust': 'splits'},
        identity_conflict=case == 'wrong_venue')
    if case != 'bounded':
        with pytest.raises(m.RecoveryError, match='replacement_rejected'):
            m.qualify_tail(h, item, fetched, DAYS[-1], price_only=True)
        return
    m.qualify_tail(h, item, fetched, DAYS[-1], price_only=True)
    assert h.store.canonical_bytes(item['rows'][:len(old)]) == h.store.canonical_bytes(old)
    assert [r['trade_date'] for r in item['new_rows']] == DAYS
    assert item['volume_policy'] == 'BLOCKED_UNRESOLVED'
    assert json.loads(item['price_only_evidence'][1])['records'][2]['high'] == 12.005


@pytest.mark.parametrize('case', ['exact', 'wrong_mic', 'wrong_basis', 'missing', 'unproven_transport'])
def test_guarded_manual_reader_attaches_only_exact_response_identity(monkeypatch, case):
    h = admission.load_helpers()
    meta = dict(symbol='XLP', interval='1day', currency='USD', exchange_timezone='America/New_York',
                exchange='NYSE Arca', mic_code='ARCX', type='ETF', adjust='splits')
    if case == 'wrong_mic':
        meta['mic_code'] = 'XNAS'
    if case == 'wrong_basis':
        meta['adjust'] = 'all'
    if case == 'missing':
        meta.pop('mic_code')
    payload = dict(meta=meta, values=[dict(datetime='2026-12-11', open='10', high='12',
                                           low='9', close='11', volume='100')])
    calls = []
    def read(*a, **kw):
        calls.append(kw)
        return payload if case == 'unproven_transport' else h.collectors._ExactUnambiguousJSON(payload)
    monkeypatch.setattr(h.collectors, '_http_json', read)
    out = h.rebaser._fetch_replacement_daily('XLP', 'SYNTHETIC', {
        'twelve_data_basic': dict(base_url='https://api.twelvedata.com',
                                  time_series_path='/time_series', interval_daily='1day'),
        'http': dict(timeout_seconds=3, user_agent='test'),
    }, outputsize=10, trade_date='2026-12-12', effective=None,
        approved_identity=dict(exchange='NYSE Arca', mic_code='ARCX', type='ETF', adjust='splits'))
    assert len(calls) == 1 and calls[0]['track_final_identity'] and calls[0]['reject_redirects']
    assert out == [bar('2026-12-11')]
    assert bool(out.verified_identity) == (case == 'exact')
    assert out.identity_conflict == (case != 'exact')


@pytest.mark.parametrize('redirect', [False, True])
def test_manual_fixed_scope_transport_and_real_git_receipt(redirect, monkeypatch):
    import unittest
    import urllib.request
    from contextlib import nullcontext
    from email.message import Message
    from io import BytesIO
    from datetime import datetime, timezone
    from unittest.mock import patch
    from test_guarded_history_recovery import RecoveryIntegrationFixture, git

    class Case(RecoveryIntegrationFixture, unittest.TestCase):
        pass

    f = Case()
    try:
        f.setUp()
        m = module()
        root = f.repo / 'data/market-data'
        old = list(map(bar, ['2026-12-01', '2026-12-02', '2026-12-03']))
        f.h.store.append_daily_bars(root, provider='twelve_data_basic', symbol='XLP',
            asset_class='etf', bars=old, series_semantics='daily_regular_ohlcv',
            shard_record_limit=2)
        git(f.repo, 'add', '.')
        git(f.repo, 'commit', '-m', 'seed scoped synthetic XLP')
        git(f.repo, 'push', 'origin', 'main')
        base = git(f.repo, 'rev-parse', 'HEAD')
        series = 'data/market-data/series/daily/twelve_data_basic/XLP/'
        index = git(f.repo, 'rev-parse', base + ':' + series + '_index.json')
        sealed = git(f.repo, 'rev-parse', base + ':' + series + '000000.json')
        f.config['collector']['twelve_data_daily'].update(
            bounded_overlap_revision_policy='price_only_volume_blocked_v1',
            require_response_identity_for_symbols=['XLP'],
            historical_revision_identity_profiles={'XLP': dict(exchange='NYSE Arca',
                mic_code='ARCX', type='ETF', adjust='splits',
                basis_mode='witnessed_same_axis_only', venue_sources=['https://example.invalid'])})
        f.access['twelve_data_basic']['base_url'] = 'https://api.twelvedata.com'
        changed = copy.deepcopy(old) + list(map(bar, DAYS))
        changed[2].update(high=12.005, low=8.995, volume=105.0)
        values = [dict(datetime=r['trade_date'], **{k: str(v) for k, v in r.items()
                  if k != 'trade_date'}) for r in changed]
        payload = f.h.collectors._ExactUnambiguousJSON(dict(values=values,
            meta=dict(symbol='XLP', interval='1day', currency='USD', exchange_timezone='America/New_York',
                      exchange='NYSE Arca', mic_code='ARCX', type='ETF', adjust='splits')))
        now = datetime(2026, 12, 13, 23, 10, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else now.astimezone(tz)

        outbound = []
        # Exercise the real opener. Only replace the network exchange.
        def exchange(handler, req):
            outbound.append(req.full_url)
            redirect_now = redirect and len(outbound) == 1
            headers = Message()
            headers['Content-Type'] = 'application/json'
            if redirect_now:
                headers['Location'] = '/unexpected-redirect'
            response = urllib.response.addinfourl(
                BytesIO(b'' if redirect_now else json.dumps(payload).encode()),
                headers, req.full_url, 302 if redirect_now else 200)
            response.msg = 'Found' if redirect_now else 'OK'
            return response

        monkeypatch.setattr(urllib.request.HTTPSHandler, 'https_open', exchange)
        context = (pytest.raises(RuntimeError, match="redirect rejected") if redirect else nullcontext())
        with patch.object(f.h.collectors, 'datetime', Clock), context as rejected:
            result = m.backfill(f.h, compute=f.compute, compute_sha=f.compute_sha,
                repo=f.repo, store_sha=base, execution_date='2026-12-13',
                historical_cutoff=DAYS[-1], request_id='321-1', config=f.config,
                universe={'daily_series': [{'symbol': 'XLP', 'asset_class': 'etf'}]},
                access=f.access, key='SYNTHETIC', clock=lambda: now,
                fixed_selector={'schema_version': 1, 'targets': [
                    {'symbol': 'XLP', 'index_blob_sha': index}]})
        if redirect:
            assert len(outbound) == 1
            progress = rejected.value.recovery_progress
            assert progress['budget_debits'] == progress['requests_attempted'] == 1
            assert progress['terminal_report_outcome'] == 'CONFIRMED'
            assert 'SYNTHETIC' not in str(rejected.value)
            final = git(f.store_remote, 'rev-parse', 'refs/heads/main')
            changed_paths = git(f.repo, 'diff', '--name-only', base, final).splitlines()
            state_prefix = 'data/market-data/collector-state/2026-12/2026-12-13-'
            assert set(changed_paths) == {
                state_prefix + 'twelve-data-budget.json',
                state_prefix + 'daily-history-tail-backfill-321-1.json',
            }
            assert git(f.repo, 'rev-parse', final + ':' + series + '_index.json') == index
            terminal = json.loads(git(f.repo, 'show', final + ':' + state_prefix
                                      + 'daily-history-tail-backfill-321-1.json'))
            assert terminal['requests_attempted'] == terminal['budget_debits'] == 1
            assert not terminal['market_fact_authority']
            assert 'retained_normalized_response' not in terminal
            assert 'volume_quarantine' not in terminal
            return
        assert len(outbound) == result['budget_debits'] == result['requests_attempted'] == 1
        assert result['status'] == 'PASS'
        final = result['store_commit_sha']
        assert git(f.store_remote, 'rev-parse', 'refs/heads/main') == final
        assert git(f.store_remote, 'rev-parse', 'refs/tags/market-data-read/' + final) == final
        assert git(f.repo, 'rev-parse', final + ':' + series + '000000.json') == sealed
        remote_index = json.loads(git(f.repo, 'show', final + ':' + series + '_index.json'))
        assert remote_index['record_count'] == 9
        assert remote_index['last_trade_date'] == DAYS[-1]
        assert remote_index['lineage_segments'][-1]['volume_policy'] == 'BLOCKED_UNRESOLVED'
        rows = []
        for shard in remote_index['shards']:
            rows.extend(json.loads(git(f.repo, 'show', final + ':' + series + shard['path']))['records'])
        assert f.h.store.canonical_bytes(rows[:3]) == f.h.store.canonical_bytes(old)
        assert [r['trade_date'] for r in rows[3:]] == DAYS
    finally:
        f.doCleanups()
