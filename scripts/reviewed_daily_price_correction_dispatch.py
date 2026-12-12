"""Default-off retained correction lane. No provider, new account or new workflow."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from scripts import prepare_reviewed_daily_price_correction as C
from scripts import reviewed_daily_price_correction_owner as A
from scripts import retained_price_only_slots as S
from scripts import retained_regular_ohlc_dispatch as transport
from scripts import reconcile_retained_soxx_dispatch as hosted
from scripts.run_private_authority_route import _remote_main
from scripts.reconcile_retained_daily import strict_json

OPERATION = 'reviewed_daily_price_correction'
ENABLED = 'REVIEWED_DAILY_PRICE_CORRECTION_ENABLED'
KIND = 'reviewed_daily_price_correction_v1'
DOMAIN = b'REVIEWED-DAILY-PRICE-CORRECTION-DISPATCH-V1\0'
RECEIPT = 'reconciliation-authority/reviewed-daily-price-correction-dispatch.json'
REVISIONS = 'reconciliation-authority/reviewed-daily-price-correction-revisions.json'
LANE = 'refs/heads/reconciliation-receipts/reviewed-daily-price-correction/'
ARCHIVE = 'refs/heads/reconciliation-archives/reviewed-daily-price-correction/'
CLAIM = 'refs/heads/reconciliation-claims/reviewed-daily-price-correction/'
HASH = re.compile('[0-9a-f]{64}')


def public_request(env):
    S.need(env.get(ENABLED) == 'true' and env.get('GITHUB_REPOSITORY_ID') == '1335059162')
    with Path(env['GITHUB_EVENT_PATH']).open('rb') as event:
        raw = event.read(262145)
    S.need(0 < len(raw) <= 262144)
    fields = strict_json(raw)['inputs']
    S.need(type(fields) is dict and set(fields) == {'operation', 'request_json', 'expected_compute_sha'}
           and fields['operation'] == OPERATION)
    raw = fields['request_json'].encode('utf-8')
    S.need(0 < len(raw) <= 192)
    request = strict_json(raw)
    S.need(type(request) is dict and set(request) == {'kind', 'commitment'} and request['kind'] == KIND)
    # Reuse the existing exact caller/workflow check, not its business authority.
    return hosted.public_request(env | {'EXPECTED_COMPUTE_SHA': fields['expected_compute_sha'],
        'REQUEST_JSON': json.dumps(request | {'kind': 'soxx_web_appendix_recovery_v1'})})


def _evidence(x):
    S.need(type(x) is dict and set(x) == {'commit', 'path', 'blob_sha', 'source'}
           and S.oid(x['commit']) and S.oid(x['blob_sha']))
    return C.Evidence(**x)


def read_bound(store, pin, commitment, receipt_commit):
    raw = C._blob(store, receipt_commit, RECEIPT)
    S.need(type(raw) is bytes and 0 < len(raw) <= 16000
           and hmac.compare_digest(hashlib.sha256(DOMAIN + raw).hexdigest(), commitment))
    doc = strict_json(raw)
    S.need(type(doc) is dict and set(doc) == {'schema_version', 'kind', 'compute_sha', 'workflow_ref',
           'store_repository_id', 'store_base', 'salt', 'permit_blob', 'signature_blob', 'revisions_blob'}
           and type(doc['schema_version']) is int and doc['schema_version'] == 1
           and doc['kind'] == KIND and doc['compute_sha'] == pin and doc['workflow_ref'] == hosted.WORKFLOW_REF
           and type(doc['store_repository_id']) is int and doc['store_repository_id'] == A.STORE_ID
           and all(S.oid(doc[k]) for k in ('store_base', 'permit_blob', 'signature_blob', 'revisions_blob'))
           and type(doc['salt']) is str and HASH.fullmatch(doc['salt']) and doc['salt'] != '0' * 64)
    base = doc['store_base']
    S.need(S.val(store, 'rev-list', '--parents', '-n1', receipt_commit).split() == [receipt_commit, base])
    changed = S.git(store, 'diff-tree', '-r', '-z', '--no-renames', '--name-status', base,
                    receipt_commit).stdout.decode().split('\0')
    S.need(changed[-1] == '' and len(changed) == 9
           and dict(zip(changed[1::2], changed[::2])) == dict.fromkeys(
               (RECEIPT, A.PERMIT, A.SIGNATURE, REVISIONS), 'A'))
    permit = A.SignedPermit(receipt_commit, doc['permit_blob'], doc['signature_blob'])
    body = strict_json(C._blob(store, receipt_commit, A.PERMIT, permit.payload_blob))
    revisions = C._blob(store, receipt_commit, REVISIONS, doc['revisions_blob'])
    S.need(0 < len(revisions) <= 4096 and type(body['scope']) is dict)
    scope = body['scope'].copy()
    S.need(scope['store_base'] == base and scope['revisions'] == hashlib.sha256(revisions).hexdigest())
    scope.update(retained=_evidence(scope['retained']), comparator=_evidence(scope['comparator']),
                 revisions=revisions)
    valid = hosted._receipt_window({'valid_from': body['not_before'], 'valid_until': body['expires_at']})
    return C.ApprovedCorrection(**scope), permit, valid


def publish_bound(compute, store, pin, receipt_ref, receipt_commit, scope, permit, valid, *,
                  run_id, compute_current, clock):
    base = scope.store_base
    def in_window():
        now = clock()
        return (valid.start <= now < valid.end
                and now.astimezone(S.ET).date().isoformat() == scope.execution_trade_date)

    S.need(in_window() and S.remote(store, S.MAIN) == base and S.remote(store, S.TAG + base) == base)
    sources = {ARCHIVE + row.commit: row.commit for row in (scope.retained, scope.comparator)}
    for ref, oid in sources.items():
        transport._protected_object(store, ref, oid)
    candidate, manifest = A.prepare_signed(store, store, store, compute, compute_sha=pin,
                                           scope=scope, permit=permit, now=clock())
    # Scope-derived verify checks the exact expected two updates and archived
    # before-images; the existing add-only publisher's closure is not sufficient.
    S.verify_exact_output_closure(store, base, candidate, manifest)
    claim = CLAIM + hashlib.sha256(scope.request_id.encode('ascii')).hexdigest()
    claim_raw = S.encode({'schema_version': 1, 'kind': KIND, 'request_id': scope.request_id,
                          'candidate': candidate, 'base': base, 'receipt': receipt_commit,
                          'manifest': manifest, 'run_id': run_id})
    claim_obj = S._commit(store, None, {'claim.json': claim_raw})
    refs = {S.MAIN: candidate, S.TAG + candidate: candidate, claim: claim_obj}

    def current():
        return (compute_current() is True and S.remote(store, S.MAIN) == base
                and S.remote(store, S.TAG + base) == base and S.remote(store, receipt_ref) == receipt_commit
                and all(S.remote(store, ref) == oid for ref, oid in sources.items())
                and in_window())

    # Existing exact-base transport atomically publishes main, retention,
    # and stable one-use claim. It never retries an unknown acknowledgement.
    S._push_expected_ref_set(store, base, refs, current)
    for oid in (candidate, claim_obj):
        S.git(store, 'fetch', '-q', '--no-tags', '--no-write-fetch-head', 'origin', oid)
    S.need(S.read(store, claim_obj, 'claim.json') == claim_raw)
    C.verify_candidate(store, store, scope, candidate, authenticate=lambda exact: exact == scope)
    S.need(all(S.remote(store, ref) == oid for ref, oid in refs.items()))
    return candidate


def run(compute, store, env, clock=lambda: datetime.now(timezone.utc)):
    pin, run_id, commitment = public_request(env)
    with hosted._environment():
        hosted._source(compute, pin)
        # Fail before Store connection if a separate reviewer was never enrolled.
        S.need(C._blob(compute, pin, A.TRUST) is not None)
    token = env.get('MARKET_DATA_STORE_TOKEN', '')
    S.need(type(token) is str and re.fullmatch('[A-Za-z0-9_.-]{8,4096}', token))
    with hosted._environment(token):
        transport.private_identity(token)
        S.val(store, 'init', '--quiet')
        S.val(store, 'remote', 'add', 'origin', hosted.STORE_URL)
        hosted._require_origins(compute, store)
        receipt_ref = LANE + pin + '/' + commitment
        receipt = S.remote(store, receipt_ref)
        transport._protected_object(store, receipt_ref, receipt)
        scope, permit, valid = read_bound(store, pin, commitment, receipt)
        return publish_bound(compute, store, pin, receipt_ref, receipt, scope, permit, valid,
                             run_id=run_id, compute_current=lambda: _remote_main(compute) == pin, clock=clock)


def main():
    try:
        with hosted._quiet(), TemporaryDirectory(prefix='reviewed-daily-correction-') as tmp:
            run(Path(__file__).resolve().parents[1], Path(tmp).resolve(), dict(os.environ))
        print('REVIEWED_DAILY_PRICE_CORRECTION_DURABLE')
        return 0
    except Exception:
        print('REVIEWED_DAILY_PRICE_CORRECTION_STOP_INSPECT_NO_RETRY')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
