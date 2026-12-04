import copy
import hashlib
from pathlib import Path

import pytest

from scripts import market_data_store as store
from scripts import retained_daily_suffix_core as core

OLDER = ('2026-11-19', '2026-11-24', '2026-11-25', '2026-11-27')
SUFFIX = ('2026-11-30', '2026-12-01', '2026-12-02')


def bar(day, **overrides):
    return dict(dict(trade_date=day, open=10., high=12., low=9., close=11., volume=100), **overrides)


def setup(root, *, already=0):
    symbol = 'VIXY'
    prior = [bar(d) for d in OLDER + SUFFIX[:already]]
    store.append_daily_bars(root, provider='twelve_data_basic', symbol=symbol, asset_class='etf',
                            bars=prior, series_semantics='daily_regular_ohlcv')
    profile = dict(exchange='CBOE', mic_code='BATS', type='ETF', adjust='splits',
                   basis_mode='witnessed_same_axis_only', venue_sources=['https://example.invalid/listing'])
    identity = {k: profile[k] for k in ('exchange', 'mic_code', 'type')}
    identity.update(symbol=symbol, interval='1day', currency='USD', exchange_timezone='America/New_York',
                    documented_default_adjust='splits', returned_basis_fields={})
    records = [bar(OLDER[0], high=12.01, volume=120), *[bar(d) for d in OLDER[1:] + SUFFIX]]
    packet = dict(schema_version=1, kind='normalized_daily_price_only_evidence', symbol=symbol,
                  execution_day='2026-12-03', records=records, volume_policy='BLOCKED_UNRESOLVED',
                  verified_response_identity=identity)
    raw = store.canonical_bytes(packet)
    digest = hashlib.sha256(raw).hexdigest()
    path = f'collector-state/2026-12/price-only-{digest}.json'
    (root/path).parent.mkdir(parents=True, exist_ok=True)
    (root/path).write_bytes(raw)
    index = core.index_relative(symbol)
    source = core.CapturedPacket(path, store.git_blob_sha_bytes(raw), raw, '2026-12-03')
    request = core.Scope(symbol, 'etf', None, SUFFIX, store.git_blob_sha_bytes((root/index).read_bytes()))
    return prior, profile, source, request, packet


@pytest.mark.parametrize('already', [0, 1, 2, 3])
def test_no_provider_preparation_keeps_original_history_and_budget(tmp_path, already):
    prior, profile, source, request, _ = setup(tmp_path, already=already)
    budget = tmp_path/'collector-state/quota.json'
    budget.write_bytes(b'original-accounting')
    changes = core.prepare(tmp_path, request, source, profile)
    assert tuple(row['trade_date'] for row in changes.rows) == SUFFIX[already:]
    if already != 3:
        core.stage(tmp_path, request, source, profile, changes)
    after, lineage = store.read_affine_ordinary_daily_series(tmp_path, provider='twelve_data_basic',
        symbol=request.symbol, asset_class='etf', identity_effective_from=None)
    assert store.canonical_bytes(after[:len(prior)]) == store.canonical_bytes(prior)
    if already != 3:
        assert lineage[-1]['volume_policy'] == 'BLOCKED_UNRESOLVED'
        assert lineage[-2]['policy_scope'] == 'entire_series'
    assert budget.read_bytes() == b'original-accounting'
    assert (tmp_path/source.path).read_bytes() == source.raw


def test_exact_index_and_packet_bytes_cannot_be_rebound(tmp_path):
    from dataclasses import replace

    _, profile, source, request, packet = setup(tmp_path)
    with pytest.raises(core.Hold):
        core.prepare(tmp_path, replace(request, index_blob='0'*40), source, profile)
    with pytest.raises(core.Hold):
        core.prepare(tmp_path, request, replace(source, blob='0'*40), profile)
    with pytest.raises(core.Hold):
        core.prepare(tmp_path, request, source, dict(profile, mic_code='ARCX'))
    with pytest.raises(core.Hold):
        core.prepare(tmp_path, replace(request, dates=(SUFFIX[0], SUFFIX[2])), source, profile)
    packet = copy.deepcopy(packet)
    packet['records'][-2]['open'] = 30.
    with pytest.raises(core.Hold):
        core.prepare(tmp_path, request, replace(source, raw=store.canonical_bytes(packet)), profile)



def test_stale_stage_cannot_write_any_data(tmp_path):
    _, profile, source, request, _ = setup(tmp_path)
    prepared = core.prepare(tmp_path, request, source, profile)
    (tmp_path/source.path).write_bytes(b'not the replay packet')
    before = {p:p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    with pytest.raises(core.Hold):
        core.stage(tmp_path, request, source, profile, prepared)
    assert {p:p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()} == before


def test_publication_scope_rejects_any_accounting_or_shadow_diff(tmp_path):
    import subprocess

    def git(*args):
        return subprocess.check_output(['git', '-C', str(tmp_path),
            '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
            '-c', 'commit.gpgsign=false', *args]).decode().strip()

    data = tmp_path/'data/market-data'
    _, profile, source, request, _ = setup(data)
    quota = data/'collector-state/quota.json'
    quota.write_bytes(b'original-accounting')
    git('init', '-q')
    git('add', '.')
    git('commit', '-qm', 'before')
    base = git('rev-parse', 'HEAD')
    prepared = core.prepare(data, request, source, profile)
    paths = core.stage(data, request, source, profile, prepared)
    expected = {Path(p).relative_to(data).as_posix(): Path(p).read_bytes() for p in paths}
    manifest_path, body = core.publication_manifest(source.accounting_day, 'fixture', [request.symbol], expected)
    output = data/manifest_path
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(body)
    git('add', '.')
    git('commit', '-qm', 'candidate')
    candidate = git('rev-parse', 'HEAD')
    core.validate_publication(tmp_path, base, candidate, source.accounting_day,
        'fixture', [request.symbol], expected)
    quota.write_bytes(b'mutated-accounting')
    git('add', '.')
    git('commit', '--amend', '--no-edit')
    with pytest.raises(core.Hold):
        core.validate_publication(tmp_path, base, git('rev-parse', 'HEAD'), source.accounting_day,
            'fixture', [request.symbol], expected)
