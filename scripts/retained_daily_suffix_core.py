"""No-provider preparation for a narrowly scoped ordinary daily continuation.

Internal only: an authenticated caller must bind CapturedPacket to the original
workflow/run/Store retention evidence, Scope to its permit and checked-out Store
base, and the profile to authorized Compute configuration. These values are not
an authorization format. Stage operates on a disposable Store tree only; no
workflow, network, Git refs, or provider ledger can be changed by this module.
"""
from dataclasses import dataclass
from datetime import date
import hashlib
import re
from pathlib import Path

from scripts import market_data_collectors as C
from scripts import market_data_store as S
from scripts import ordinary_retained_handoff as H
from scripts.reviewed_equity_calendar import missing_repair_sessions


class Hold(ValueError):
    """Scope cannot be proved without querying a provider or rewriting history."""


@dataclass(frozen=True)
class CapturedPacket:
    path: str
    blob: str
    raw: bytes
    accounting_day: str


@dataclass(frozen=True)
class Scope:
    symbol: str
    asset_class: str
    effective_from: str | None
    dates: tuple[str, ...]
    index_blob: str


@dataclass(frozen=True)
class Prepared:
    rows: tuple[dict, ...]
    previous_bytes: bytes
    evidence_sha256: str
    quarantine_historical_volume: bool


BASIS_KEYS = frozenset({'adjust', 'adjustment', 'adjustment_semantics', 'adjusted'})


def _need(ok):
    if not ok:
        raise Hold('RETAINED_DAILY_SUFFIX_NOT_PROVED')


def index_relative(symbol):
    _need(type(symbol) is str and re.fullmatch(r'[A-Z0-9][A-Z0-9.-]{0,19}',symbol))
    return Path('series/daily') / C.TWELVE_PROVIDER / symbol / '_index.json'


def _approved_packet(source, scope, profile, root):
    expected = C._approved_daily_identity(scope.symbol, {scope.symbol: profile})
    _need(expected is not None and scope.asset_class == ('etf' if expected['type'] == 'ETF' else 'stocks'))
    _need(type(source.raw) is bytes and 0 < len(source.raw) <= 4_000_000)
    day = source.accounting_day
    _need(date.fromisoformat(day).isoformat() == day)
    digest = hashlib.sha256(source.raw).hexdigest()
    _need(source.path == f'collector-state/{day[:7]}/price-only-{digest}.json'
          and S.git_blob_sha_bytes(source.raw) == source.blob
          and S.read_local_source_volume_packet(root, source.path) == source.raw)
    packet = H._json(source.raw)
    _need(type(packet.get('schema_version')) is int and packet['schema_version'] == 1
          and packet['kind'] == 'normalized_daily_price_only_evidence'
          and packet['symbol'] == scope.symbol and packet['execution_day'] == day
          and packet['volume_policy'] == 'BLOCKED_UNRESOLVED')
    meta = packet['verified_response_identity']
    required = dict(symbol=scope.symbol, interval='1day', currency='USD',
                    exchange_timezone='America/New_York', documented_default_adjust=expected['adjust'],
                    exchange=expected['exchange'], mic_code=expected['mic_code'])
    basis_fields = meta['returned_basis_fields']
    _need(set(meta) == set(required) | {'returned_basis_fields', 'type'}
          and all(meta[k] == v for k, v in required.items())
          and meta['type'].casefold() == expected['type'].casefold()
          and type(basis_fields) is dict and set(basis_fields) <= BASIS_KEYS
          and all(v == expected['adjust'] for v in basis_fields.values()))
    records = packet['records']
    _need(type(records) is list and 1 <= len(records) <= 100)
    dates = [row['trade_date'] for row in records]
    _need(dates == sorted(set(dates)))
    eligible = [row for row in records if row['trade_date'] < day
                and (scope.effective_from is None or row['trade_date'] >= scope.effective_from)]
    # Narrow initial scope: no absent wire volume, partial row, or field repair.
    _need(eligible and all(C.classify_daily_overlap(row, row)['price_eligible'] for row in eligible))
    return C._NormalizedDailyRows(eligible, verified_identity=meta), digest


def _prepare(root, scope, source, profile):
    index = root / index_relative(scope.symbol)
    _need(type(scope.dates) is tuple and 1 <= len(scope.dates) <= 3
          and re.fullmatch(r'[0-9a-f]{40}', scope.index_blob))
    sessions = sorted(missing_repair_sessions(source.accounting_day))
    _need(scope.dates == tuple(sessions[-len(scope.dates):]))
    existing, segments = S.read_affine_ordinary_daily_series(root, provider=C.TWELVE_PROVIDER,
        symbol=scope.symbol, asset_class=scope.asset_class, identity_effective_from=scope.effective_from)
    _need(existing and S.git_blob_sha_bytes(index.read_bytes()) == scope.index_blob)
    records, digest = _approved_packet(source, scope, profile, root)
    retained = {row['trade_date']: row for row in existing}
    candidates = {row['trade_date']: row for row in records}
    _need(all(day in candidates for day in scope.dates))

    blocked_indices = set()
    for segment in segments:
        if segment.get('volume_policy') == 'BLOCKED_UNRESOLVED':
            _need(type(segment.get('start')) is int and type(segment.get('end')) is int
                  and 0 <= segment['start'] <= segment['end'] < len(existing))
            blocked_indices.update(range(segment['start'],segment['end']+1))
    blocked = {existing[i]['trade_date'] for i in blocked_indices}
    def compare(old, row):
        return C._ordinary_daily_overlap(old, row, blocked_old_volume=row['trade_date'] in blocked)
    _need(all(compare(retained[d], candidates[d])['price_eligible'] for d in scope.dates if d in retained))
    lower_day = existing[-1]['trade_date']
    missing = tuple(d for d in scope.dates if d not in retained)
    if not missing:
        return Prepared((), S.canonical_bytes(existing), digest, False)
    appended = tuple(row for row in records if row['trade_date'] > lower_day)
    _need(tuple(row['trade_date'] for row in appended) == missing)
    conflicts = []
    saw_volume_revision = False
    for row in records:
        old = retained.get(row['trade_date'])
        if old is None:
            continue
        classification = compare(old, row)
        saw_volume_revision |= 'volume' in classification['changed_fields']
        if not classification['price_eligible']:
            conflicts.append((old, row, classification))
    _need(C._can_defer_daily_revision(existing, records, conflicts, source.accounting_day,
        records, blocked))
    # If the native collector would withhold volume because it witnessed a
    # previous physically absent capture volume, don't restore it in replay.
    suppress_volume = any(date in blocked and 'volume' not in retained[date]
                          and compare(retained[date], candidates[date])['price_eligible']
                          for date in blocked & candidates.keys())
    if suppress_volume:
        appended = tuple({k:v for k,v in row.items() if k!='volume'} for row in appended)
    return Prepared(appended, S.canonical_bytes(existing), digest, saw_volume_revision)


def prepare(root, scope, source, profile):
    try:
        return _prepare(Path(root), scope, source, profile)
    except Hold:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise Hold('RETAINED_DAILY_SUFFIX_NOT_PROVED') from exc


def stage(root, scope, source, profile, prepared):
    """Re-derive before writing; caller must discard scratch on any exception."""
    root = Path(root)
    _need(type(prepared) is Prepared and prepared == prepare(root, scope, source, profile))
    if not prepared.rows:
        return ()
    if prepared.quarantine_historical_volume:
        S.quarantine_daily_volume(root, provider=C.TWELVE_PROVIDER, symbol=scope.symbol,
            evidence_path=source.path, evidence_sha256=prepared.evidence_sha256,
            observed_trade_date=source.accounting_day)
    result = S.append_daily_bars(root, provider=C.TWELVE_PROVIDER, symbol=scope.symbol,
        asset_class=scope.asset_class, identity_effective_from=scope.effective_from,
        series_semantics='daily_regular_ohlcv', bars=prepared.rows,
        lineage=dict(ingest_kind='collector_price_only_revision_v1',
            ingest_trade_date=source.accounting_day, volume_policy='BLOCKED_UNRESOLVED',
            normalized_evidence_path=source.path, normalized_evidence_sha256=prepared.evidence_sha256))
    after, _ = S.read_affine_ordinary_daily_series(root, provider=C.TWELVE_PROVIDER,
        symbol=scope.symbol, asset_class=scope.asset_class, identity_effective_from=scope.effective_from)
    _need(result.changed and S.canonical_bytes(after[:-len(prepared.rows)]) == prepared.previous_bytes
          and S.canonical_bytes(after[-len(prepared.rows):]) == S.canonical_bytes(list(prepared.rows)))
    return result.paths


def publication_manifest(accounting_day, request_id, symbols, expected_outputs):
    """Deterministic closure for one bounded set of scratch-derived series outputs."""
    _need(type(accounting_day) is str and date.fromisoformat(accounting_day).isoformat() == accounting_day
          and type(request_id) is str and re.fullmatch(r'[A-Za-z0-9._-]{1,96}',request_id)
          and 1 <= len(symbols) <= 2 and len(set(symbols)) == len(symbols)
          and type(expected_outputs) is dict and 1 <= len(expected_outputs) <= 8)
    indexes = [index_relative(symbol).as_posix() for symbol in symbols]
    _need(all(path in expected_outputs for path in indexes))
    prefixes = [str(Path(index).parent) for index in indexes]
    for path, raw in expected_outputs.items():
        _need(type(path) is str and type(raw) is bytes and 0 < len(raw) <= 4_000_000
              and (path in indexes or any(re.fullmatch(re.escape(prefix)+r'/[0-9]{6}\.json', path)
                                          for prefix in prefixes)))
    token = hashlib.sha256(request_id.encode('ascii')).hexdigest()[:16]
    manifest = f'collector-state/{accounting_day[:7]}/{accounting_day}-retained-daily-suffix-{token}-publication.json'
    body = S.canonical_bytes(dict(schema_version=1, request_id=request_id,
        trade_date=accounting_day, stage='retained_daily_suffix_replay',
        required_outputs=[dict(path=path,blob_sha=S.git_blob_sha_bytes(raw))
                          for path,raw in sorted(expected_outputs.items())]))
    return manifest, body


def validate_publication(repo, base, candidate, accounting_day, request_id, symbols, expected_outputs):
    """Verify exact scratch output and one-parent closure before any remote publication."""
    from scripts import push_proof_store_commit as P
    from scripts import retained_price_only_slots as G

    # The future authenticated controller must run again on independent remote
    # readback and preserve exact base/authority checks surrounding atomic CAS.
    try:
        _need(G.oid(base) and G.oid(candidate) and base != candidate)
        _need(G.val(repo,'rev-list','--parents','-n1',candidate).split() == [candidate,base])
        manifest, raw = publication_manifest(accounting_day, request_id, symbols, expected_outputs)
        full = G.ROOT + manifest
        _need(G.read(repo,base,full) is None and G.read(repo,candidate,full) == raw)
        P.verify_exact_output_closure(repo,base,candidate,full)
        _need(all(G.read(repo,candidate,G.ROOT+path) == body for path,body in expected_outputs.items()))
        return full
    except (G.Hold, P.StorePushError, OSError, TypeError, ValueError) as exc:
        raise Hold('RETAINED_DAILY_SUFFIX_OUTPUT_NOT_PROVED') from exc
