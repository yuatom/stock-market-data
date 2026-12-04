"""Compose authenticated retained ordinary input with the existing suffix writer.

Writes only to the caller's disposable replay checkout. This does not authorize
a call, acquire source evidence, reserve a request, or publish production data.
Discard the checkout on failure; only the exact verified closure can advance.
"""
from hashlib import sha256
from pathlib import Path

from scripts import retained_daily_suffix_core as core
from scripts import retained_daily_suffix_origin as origin


def prepare_and_stage(root, *, receipt_id, origin_scope, authenticated_origin,
                      acquired_receipt, symbol_scopes, production_profiles):
    paths = set()
    changes = {}
    root = Path(root).absolute()
    witnesses = origin.verify_durable_origin(authenticated_origin, origin_scope, acquired_receipt)
    core._need(set(witnesses) == set(symbol_scopes))
    prepared = []
    for symbol, proof in sorted(witnesses.items()):
        scope = symbol_scopes[symbol]
        core._need(type(scope) is core.Scope and scope.symbol == symbol)
        packet_path = root / proof['path']
        raw = packet_path.read_bytes()
        core._need(sha256(raw).hexdigest() == proof['body_sha256'])
        source = core.CapturedPacket(proof['path'], proof['blob'], raw, origin_scope['accounting_day'])
        profile = production_profiles[symbol]
        candidate = core.prepare(root, scope, source, profile)
        prepared.append((scope, source, profile, candidate))
    for scope, source, profile, candidate in prepared:
        changed = core.stage(root, scope, source, profile, candidate)
        if changed:
            changes[scope.symbol] = tuple(row['trade_date'] for row in candidate.rows)
        for path in changed:
            relative = Path(path).relative_to(root).as_posix()
            core._need(relative not in paths)
            paths.add(relative)
    if not paths:
        return {}, None, {}
    outputs = {p: (root / p).read_bytes() for p in paths}
    manifest_path, manifest = core.publication_manifest(
        origin_scope['accounting_day'], receipt_id, tuple(changes), outputs)
    return changes, (manifest_path, manifest), outputs
