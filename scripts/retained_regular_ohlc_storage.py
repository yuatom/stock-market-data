"""Assemble and read back a local, unreferenced 11/27 OHLC staging object.

Only Git objects in the caller's isolated repository are read/written. This
module exposes no push, tag, ref, acquisition, or production admission path.
The supplied source pins must come from independently established custody;
their closure is checked, not reinterpreted as an active use permission.
"""
from dataclasses import dataclass
from pathlib import Path
from subprocess import SubprocessError

from scripts import retained_price_only_slots as S
from scripts import retained_regular_ohlc_preview as preview
from scripts import verify_store_publication as V
from scripts.push_proof_store_commit import StorePushError

DAY = "2026-11-27"
MICS = {"SOXX": "XNMS", "SPY": "ARCX"}
PROOF = "reconciliation-authority/qualified-publisher-evidence.json"
MANIFEST = S.ROOT + "collector-state/retained-regular-ohlc-staging-" + DAY + ".json"


class StagingHold(ValueError):
    """The typed offline closure is unavailable, partial, or conflicting."""


@dataclass(frozen=True)
class Source:
    commit: str
    raw_blob: str
    proof_blob: str


@dataclass(frozen=True)
class Staged:
    status: str
    commit: str
    manifest: str | None = MANIFEST


def record_path(symbol):
    S.need(symbol in MICS)
    return S.ROOT + f"recovery/staging/regular-ohlc/v1/{MICS[symbol]}/{symbol}/regular/{DAY}.json"


def symbol_manifest_path(symbol):
    S.need(symbol in MICS)
    return S.ROOT + f"collector-state/retained-regular-ohlc-staging-{symbol}-{DAY}.json"


def _commit_type(repo, commit):
    S.need(S.oid(commit) and S.val(repo, "cat-file", "-t", commit) == "commit")


def _rows_and_files(repo, sources, *, symbol=None):
    symbols = tuple(MICS) if symbol is None else (symbol,)
    manifest = MANIFEST if symbol is None else symbol_manifest_path(symbol)
    S.need(type(sources) is dict and set(sources) == set(symbols))
    rows, files, bindings = [], {}, []
    for symbol in symbols:
        mic = MICS[symbol]
        src = sources[symbol]
        S.need(type(src) is Source and S.oid(src.raw_blob) and S.oid(src.proof_blob))
        _commit_type(repo, src.commit)
        path = f"reconciliation-evidence/eodhd/{symbol}/{DAY}/source-export.json"
        raw = S.read(repo, src.commit, path)
        proof = S.read(repo, src.commit, PROOF)
        S.need(type(raw) is bytes and 0 < len(raw) < 48000 and S.blob(raw) == src.raw_blob
               and type(proof) is bytes and 0 < len(proof) <= 128000 and S.blob(proof) == src.proof_blob)
        observations = S.parse(proof)["observations"]
        S.need(type(observations) is list and len(observations) == 1)
        obs = observations[0]
        digest = S.sha(raw)
        S.need(type(obs) is dict and all(obs.get(k) == v for k, v in
               dict(trade_date=DAY, source_id="eodhd_eod", raw_path=path,
                    raw_blob=src.raw_blob, raw_sha256=digest).items()))
        row = preview.build(raw, source_commit=src.commit, source_blob=src.raw_blob,
                            symbol=symbol, mic=mic, trade_date=DAY)
        row["first_known"] = dict(status="unverified", at=None, evidence_ref=None)
        rows.append(row)
        files[record_path(symbol)] = S.encode(row)
        bindings.append(dict(symbol=symbol, source_commit=src.commit, raw_path=path,
                             raw_blob=src.raw_blob, raw_sha256=digest, proof_blob=src.proof_blob))
    required = [dict(path=path.removeprefix(S.ROOT), blob_sha=S.blob(raw)) for path, raw in sorted(files.items())]
    request_id = "retained-ohlc-staging-" + S.sha(b"retained-regular-ohlc-staging/v1\0" + S.encode(bindings))[:32]
    files[manifest] = S.encode(dict(schema_version=1, request_id=request_id, trade_date=DAY,
        stage="retained_regular_ohlc_staging", required_outputs=required, source_bindings=bindings))
    return tuple(rows), files, manifest


def _read_closure(repo, commit, files, manifest):
    S.need(all(S.read(repo, commit, path) == raw for path, raw in files.items()))
    outputs = V._verify_required_manifest(repo, commit, manifest)
    S.need({r["path"]: r["blob_sha"] for r in outputs} ==
           {p: S.blob(raw) for p, raw in files.items() if p != manifest})

_CLOSURE_FAULTS = (OSError, SubprocessError, S.Hold, StorePushError, V.StorePublicationError,
                   ValueError, TypeError, KeyError, AttributeError, RecursionError)


def _readback(repo, base, candidate, sources, *, symbol=None):
    try:
        _commit_type(repo, base)
        _commit_type(repo, candidate)
        rows, files, manifest = _rows_and_files(repo, sources, symbol=symbol)
        S._candidate(repo, base, candidate, files, manifest)
        return rows
    except _CLOSURE_FAULTS:
        raise StagingHold("retained regular OHLC staging readback refused") from None


def readback(repo: Path, base: str, candidate: str, sources: dict[str, Source]):
    """Verify the original combined, directly parented add-only bundle."""
    return _readback(repo, base, candidate, sources)


def readback_symbol(repo: Path, base: str, candidate: str, symbol: str, source: Source):
    """Verify only the one staged row, local parent, and its original proof."""
    return _readback(repo, base, candidate, {symbol: source}, symbol=symbol)[0]


def _stage(repo, base, sources, *, symbol=None):
    try:
        _commit_type(repo, base)
        _, files, manifest = _rows_and_files(repo, sources, symbol=symbol)
        if symbol is None and S.read(repo, base, MANIFEST) is None:
            if any(S.read(repo, base, symbol_manifest_path(name)) is not None for name in MICS):
                # Both independently complete is a group no-op, not a third
                # publication or a fabricated combined manifest.
                for name in MICS:
                    _, one, single = _rows_and_files(repo, {name: sources[name]}, symbol=name)
                    _read_closure(repo, base, one, single)
                return Staged("already_staged", base, None)
        present = [S.read(repo, base, p) is not None for p in files]
        if any(present):
            S.need(all(present))
            _read_closure(repo, base, files, manifest)
            return Staged("already_staged", base, manifest)
        candidate = S._commit(repo, base, files)
        S._candidate(repo, base, candidate, files, manifest)
        return Staged("staged", candidate, manifest)
    except _CLOSURE_FAULTS:
        raise StagingHold("retained regular OHLC staging refused") from None


def stage(repo: Path, base: str, sources: dict[str, Source]):
    """Keep the legacy local combined mode; prefer stage_symbol for new work."""
    return _stage(repo, base, sources)


def stage_symbol(repo: Path, base: str, symbol: str, source: Source):
    """Stage only this approved symbol; the sibling is not read or required."""
    return _stage(repo, base, {symbol: source}, symbol=symbol)
