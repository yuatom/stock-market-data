"""Prepare one signed legacy price correction; no production writes or CLI."""
from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import hashlib
from pathlib import Path
import re

from scripts import prepare_reviewed_daily_price_correction as C
from scripts import ordinary_retained_hosted_jobs as keys
from scripts import retained_price_only_slots as S
from scripts.retained_price_only_source_trust import SPKI
from scripts.reconcile_retained_daily import strict_json

TRUST = 'config/reviewed-daily-price-correction-owner-trust.json'
PERMIT = 'reconciliation-authority/reviewed-daily-price-correction-permit.json'
SIGNATURE = 'reconciliation-authority/reviewed-daily-price-correction-permit.ed25519'
PURPOSE = 'exact_legacy_daily_price_correction_only'
DOMAIN = b'REVIEWED-LEGACY-DAILY-PRICE-CORRECTION-OWNER-V1\0'
STORE_ID = 1335101677


@dataclass(frozen=True)
class SignedPermit:
    commit: str
    payload_blob: str
    signature_blob: str


def payload_fields(scope: C.ApprovedCorrection, compute_sha: str) -> dict:
    """Fields the private issuer must check against authenticated source receipts."""
    scope_fields = asdict(scope)
    scope_fields['revisions'] = hashlib.sha256(scope.revisions).hexdigest()
    return {'schema_version': 1, 'purpose': PURPOSE, 'compute_sha': compute_sha,
            'store_repository_id': STORE_ID, 'scope': scope_fields}


def _limit(raw, low: int, high: int) -> bool:
    return type(raw) is bytes and low <= len(raw) <= high


def prepare_signed(store: Path, evidence: Path, private_permits: Path, compute: Path, *,
                   compute_sha: str, scope: C.ApprovedCorrection, permit: SignedPermit,
                   now: datetime) -> tuple[str, str]:
    """Verify an independently signed scope and build an unattached Store candidate.

    Trust enrollment is deliberately separate from existing narrow production
    keys. This function never creates a permit, updates a ref or accesses a network.
    """
    C._commit(compute, compute_sha)
    C._commit(private_permits, permit.commit)
    trust_raw = C._blob(compute, compute_sha, TRUST)
    C.require(_limit(trust_raw, 1, 4096), 'CORRECTION_OWNER_TRUST_NOT_ENROLLED')
    trust = strict_json(trust_raw)
    C.require(type(trust) is dict and set(trust) ==
              {'schema_version', 'purpose', 'issuer', 'public_key_der'}
              and type(trust['schema_version']) is int and trust['schema_version'] == 1
              and trust['purpose'] == PURPOSE and type(trust['issuer']) is str
              and re.fullmatch('[a-z][a-z0-9_]{0,63}', trust['issuer']),
              'CORRECTION_OWNER_TRUST_INVALID')
    try:
        key = base64.b64decode(trust['public_key_der'], validate=True)
        C.require(len(key) == 44 and key.startswith(SPKI)
                  and base64.b64encode(key).decode('ascii') == trust['public_key_der'],
                  'CORRECTION_OWNER_TRUST_INVALID')
        raw = C._blob(private_permits, permit.commit, PERMIT, permit.payload_blob)
        sig = C._blob(private_permits, permit.commit, SIGNATURE, permit.signature_blob)
        C.require(_limit(raw, 1, 16000) and _limit(sig, 64, 64),
                  'CORRECTION_OWNER_PERMIT_INVALID')
        doc = strict_json(raw)
        expected = payload_fields(scope, compute_sha) | {'issuer': trust['issuer']}
        C.require(type(doc) is dict and set(doc) == set(expected) | {'not_before', 'expires_at'}
                  and all(S.encode(doc[k]) == S.encode(v) for k, v in expected.items()),
                  'CORRECTION_OWNER_PERMIT_SCOPE_CHANGED')
        start, end = S.stamp(doc['not_before']), S.stamp(doc['expires_at'])
        C.require(start <= now < end <= start + timedelta(hours=1),
                  'CORRECTION_OWNER_PERMIT_EXPIRED')
        keys.verify_bundle(trust['public_key_der'], DOMAIN + raw, sig)
    except C.CorrectionCandidateError:
        raise
    except (ValueError, TypeError, OSError, RuntimeError) as exc:
        raise C.CorrectionCandidateError('CORRECTION_OWNER_PERMIT_INVALID') from exc

    # The owner-only tranche must consume actual producer-shaped retained
    # evidence, not the legacy generic preparation envelope.
    _, primary, native_day = C._read_evidence(evidence, scope.retained, scope)
    _, comparator, _ = C._read_evidence(evidence, scope.comparator, scope)
    C.require(native_day is not None and primary == comparator,
              'CORRECTION_OWNER_NATIVE_PAIR_REQUIRED')
    return C.prepare_candidate(store, evidence, scope, authenticate=lambda exact: exact == scope)
