from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts import market_data_store as S
from scripts import retained_verified_price_correction as P
from scripts import prepare_reviewed_daily_price_correction as C
from scripts.verify_store_publication import verify_publication
from push_proof_store_commit import StorePushError, push_exact, verify_exact_output_closure


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), '-c', 'user.name=review fixture',
                                    '-c', 'user.email=fixture@example.invalid',
                                    '-c', 'commit.gpgsign=false', *args]).strip()


def bar(day, **fields):
    return dict(dict(trade_date=day,open=10.0,high=12.0,low=9.0,close=11.0,volume=100), **fields)


class ReviewedCorrection(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.repo = root / 'store'
        self.evidence = root / 'evidence'
        for path in (self.repo, self.evidence):
            path.mkdir()
            git(path, 'init', '-q')
        self.rows = [bar('2026-11-20'), bar('2026-11-23'), bar('2026-11-24')]
        S.append_daily_bars(self.repo / C.ROOT, provider=C.VENDOR, symbol='AAA', asset_class='stocks',
                            bars=self.rows, series_semantics='daily_regular_ohlcv', shard_record_limit=2)
        git(self.repo, 'add', '.'); git(self.repo, 'commit', '-qm', 'base')
        self.base = git(self.repo, 'rev-parse', 'HEAD').decode()
        self.series = C.ROOT + 'series/daily/twelve_data_basic/AAA/'
        self.index = self.series + '_index.json'
        self.active = self.series + '000002.json'
        self.rows = S.read_daily_series(self.repo / C.ROOT, provider=C.VENDOR, symbol="AAA")
        self.retained = [dict(r) for r in self.rows]
        self.retained[-1].update(high=13.0,volume=300.0)
        self.independent = [bar('2026-11-24',high=13.0,volume=250.0)]
        self.review = [dict(trade_date='2026-11-24',
                            expected_old_row_sha256=P.row_sha256(self.rows[-1]),
                            fields={'high':'13.00'})]
        self.scope = C.ApprovedCorrection('unit-tested', self.base,
            git(self.repo, 'rev-parse', self.base + ':' + self.index).decode(),
            git(self.repo, 'rev-parse', self.base + ':' + self.active).decode(),
            'AAA', 'stocks', None, '2026-11-25',
            self.evidence_source('twelve_data', self.retained),
            self.evidence_source('sp_global_market_intelligence', self.independent),
            S.canonical_bytes(self.review))

    def evidence_source(self, provider, records, **fields):
        path = C.ROOT + 'collector-state/2026-11/' + provider.replace('_','-') + '.json'
        p = self.evidence / path
        p.parent.mkdir(parents=True,exist_ok=True)
        value = dict(dict(schema_version=1,source=provider,symbol='AAA',asset_class='stocks',
                     identity_effective_from=None,currency='USD',session='regular',interval='1d',
                     adjustment_semantics='provider_reported',records=records), **fields)
        p.write_bytes(S.canonical_bytes(value) + b'\n')
        git(self.evidence, 'add', path)
        git(self.evidence, 'commit', '-qm', 'retain evidence')
        commit = git(self.evidence, 'rev-parse', 'HEAD').decode()
        return C.Evidence(commit,path,git(self.evidence,'rev-parse',commit + ':' + path).decode(),provider)

    def native_retained(self, **overrides):
        basis = dict(symbol='AAA', interval='1day', currency='USD',
                     exchange_timezone='America/New_York', exchange='NASDAQ',
                     mic_code='XNGS', type='Common Stock', documented_default_adjust='splits',
                     returned_basis_fields={'adjust': 'splits'})
        value = dict(schema_version=1, kind='normalized_daily_price_only_evidence',
                     symbol='AAA', execution_day='2026-11-25', records=self.retained,
                     volume_policy='BLOCKED_UNRESOLVED', verified_response_identity=basis)
        value.update(overrides)
        raw = S.canonical_bytes(value)
        path = C.ROOT + 'collector-state/2026-11/price-only-' + hashlib.sha256(raw).hexdigest() + '.json'
        p = self.evidence / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        git(self.evidence, 'add', path); git(self.evidence, 'commit', '-qm', 'retain actual packet shape')
        commit = git(self.evidence, 'rev-parse', 'HEAD').decode()
        return C.Evidence(commit, path, git(self.evidence, 'rev-parse', commit + ':' + path).decode(), 'twelve_data')

    def qualified_independent(self, **overrides):
        identity = dict(mic_code='XNGS', exchange='NASDAQ', adjustment='splits')
        identity.update(overrides)
        return self.evidence_source('sp_global_market_intelligence', self.independent,
                                    schema_version=2, venue_basis_identity=identity)

    def test_current_collector_packet_publishes_through_isolated_transport(self):
        retained = self.native_retained()
        scope = replace(self.scope, retained=retained, comparator=self.qualified_independent())
        bare = self.local_transport()
        candidate, manifest = self.candidate(scope)
        git(self.repo, 'checkout', '--quiet', '--detach', candidate)
        self.assertEqual(C.verify_candidate(self.repo, self.evidence, scope, candidate,
                                           authenticate=lambda c: c == scope), manifest)
        verify_exact_output_closure(self.repo, self.base, candidate, manifest)
        push_exact(self.repo, self.base, candidate, attempts=1)
        verify_publication(self.repo, candidate, required_manifest=manifest)
        self.assertEqual(git(bare, 'rev-parse', 'refs/heads/main').decode(), candidate)
        self.assertEqual(S.read_daily_series(self.repo/C.ROOT,provider=C.VENDOR,symbol='AAA'),
                         self.rows[:-1]+[dict(self.rows[-1],high=13.0)])
        audit_path = next(path for path in git(self.repo,'diff','--name-only',self.base,candidate).decode().splitlines()
                          if path.endswith('/audit.json'))
        audit = json.loads(git(self.repo,'show',candidate+':'+audit_path))
        self.assertEqual(audit['retained']['blob_sha'], retained.blob_sha)

    def test_current_collector_packet_requires_same_returned_basis_and_venue(self):
        retained = self.native_retained()
        for comparator in (self.scope.comparator, self.qualified_independent(mic_code='XNYS'),
                           self.qualified_independent(adjustment='none')):
            with self.subTest(comparator=comparator), self.assertRaisesRegex(C.CorrectionCandidateError, 'VENUE_BASIS_MISMATCH'):
                self.candidate(replace(self.scope, retained=retained, comparator=comparator))
        independent = self.qualified_independent()
        with self.assertRaisesRegex(C.CorrectionCandidateError, 'NATIVE_IDENTITY_REQUIRED'):
            self.candidate(replace(self.scope, retained=self.native_retained(verified_response_identity=None),
                                   comparator=independent))
        missing_returned = dict(symbol='AAA', interval='1day', currency='USD',
                                exchange_timezone='America/New_York', exchange='NASDAQ',
                                mic_code='XNGS', type='Common Stock', documented_default_adjust='splits',
                                returned_basis_fields={})
        with self.assertRaisesRegex(C.CorrectionCandidateError, 'NATIVE_IDENTITY_REQUIRED'):
            self.candidate(replace(self.scope, retained=self.native_retained(verified_response_identity=missing_returned),
                                   comparator=independent))

    def test_native_latest_64_corrects_a_long_series_without_rewriting_older_rows(self):
        from datetime import date, timedelta
        self.repo = self.repo.parent / 'long-store'
        self.repo.mkdir()
        git(self.repo, 'init', '-q')
        first = date(2026, 6, 18)
        rows = [bar((first + timedelta(days=i)).isoformat(), volume=100 + i)
                for i in range(160)]
        S.append_daily_bars(self.repo / C.ROOT, provider=C.VENDOR, symbol='AAA', asset_class='stocks',
                            bars=rows, series_semantics='daily_regular_ohlcv', shard_record_limit=80)
        git(self.repo, 'add', '.'); git(self.repo, 'commit', '-qm', 'long series')
        self.base = git(self.repo, 'rev-parse', 'HEAD').decode()
        index = json.loads(git(self.repo, 'show', self.base + ':' + self.index))
        self.active = self.series + index['shards'][-1]['path']
        self.assertEqual(len(index['shards']), 2)
        old = S.read_daily_series(self.repo / C.ROOT, provider=C.VENDOR, symbol='AAA')
        self.assertEqual(old[-1]['trade_date'], '2026-11-24')
        self.retained = [dict(row) for row in old[-64:]]
        self.retained[-1].update(high=13.0, volume=500)
        self.independent = [dict(self.retained[-1], volume=300)]
        revisions = [dict(trade_date=old[-1]['trade_date'],
                          expected_old_row_sha256=P.row_sha256(old[-1]),
                          fields={'high':'13.00'})]
        scope = replace(self.scope, store_base=self.base,
                        index_blob_sha=git(self.repo,'rev-parse',self.base+':'+self.index).decode(),
                        active_shard_blob_sha=git(self.repo,'rev-parse',self.base+':'+self.active).decode(),
                        retained=self.native_retained(), comparator=self.qualified_independent(),
                        revisions=S.canonical_bytes(revisions))
        candidate, _ = self.candidate(scope)
        sealed = self.series + index['shards'][0]['path']
        self.assertEqual(git(self.repo,'show',candidate+':'+sealed),
                         git(self.repo,'show',self.base+':'+sealed))
        before = json.loads(git(self.repo,'show',self.base+':'+self.active))['records']
        after = json.loads(git(self.repo,'show',candidate+':'+self.active))['records']
        self.assertGreater(len(before),64)
        self.assertEqual(S.canonical_bytes(after[:-1]), S.canonical_bytes(before[:-1]))
        self.assertEqual(after[-1], dict(before[-1], high=13.0))

        packet = self.retained
        try:
            self.retained = packet[:10] + packet[11:]
            missing = self.native_retained()
            with self.assertRaisesRegex(P.CorrectionError, 'retained packet omits an existing date'):
                self.candidate(replace(scope, retained=missing))
            self.retained = [dict(row) for row in packet]
            self.retained[0]['high'] = 13.0  # Earlier overlap remains checked.
            bad = self.native_retained()
            with self.assertRaisesRegex(P.CorrectionError, 'unreviewed price revision'):
                self.candidate(replace(scope, retained=bad))
        finally:
            self.retained = packet

    def test_correction_refuses_exact_absence_proof_target_and_preserves_neighbor(self):
        self.repo = self.repo.parent / 'source-volume-store'
        self.repo.mkdir()
        git(self.repo, 'init', '-q')
        root = self.repo / C.ROOT
        first = bar('2026-11-24')
        first.pop('volume')
        last = bar('2026-11-25')
        packet = S.canonical_bytes(dict(kind='normalized_daily_price_only_evidence', symbol='AAA',
             execution_day='2026-11-26', records=[first, last], schema_version=1,
             volume_policy='BLOCKED_UNRESOLVED'))
        digest = hashlib.sha256(packet).hexdigest()
        relative = f'collector-state/2026-11/price-only-{digest}.json'
        (root / relative).parent.mkdir(parents=True)
        (root / relative).write_bytes(packet)
        S.append_daily_bars(root, provider=C.VENDOR, symbol='AAA', asset_class='stocks', bars=[first, last],
            series_semantics='daily_regular_ohlcv', lineage={'ingest_trade_date':'2026-11-26'},
            source_missing_volume_lineage={'normalized_evidence_path':relative,'normalized_evidence_sha256':digest})
        git(self.repo,'add','.'); git(self.repo,'commit','-qm','source volume explicitly absent')
        self.base = git(self.repo,'rev-parse','HEAD').decode()
        index = json.loads(git(self.repo,'show',self.base+':'+self.index))
        self.active = self.series + index['shards'][-1]['path']
        old, segments = S.read_affine_ordinary_daily_series(root, provider=C.VENDOR, symbol='AAA',
                                                            asset_class='stocks', identity_effective_from=None)
        prior = S.row_local_source_volume_dates(
            old, segments, symbol='AAA', read_packet=lambda name:(root/name).read_bytes())
        self.assertEqual(prior, {'2026-11-24'})

        def scope_for(i):
            self.retained = [dict(row) for row in old]
            self.retained[i]['high'] = 13.0
            self.independent = [dict(self.retained[i])]
            revs = S.canonical_bytes([dict(trade_date=old[i]['trade_date'],
                                           expected_old_row_sha256=P.row_sha256(old[i]),
                                           fields={'high':'13.00'})])
            return replace(self.scope, store_base=self.base, execution_trade_date='2026-11-26',
                        index_blob_sha=git(self.repo,'rev-parse',self.base+':'+self.index).decode(),
                        active_shard_blob_sha=git(self.repo,'rev-parse',self.base+':'+self.active).decode(),
                        retained=self.native_retained(execution_day='2026-11-26'),
                        comparator=self.qualified_independent(), revisions=revs)

        with self.assertRaisesRegex(C.CorrectionCandidateError, 'SOURCE_VOLUME_ABSENCE_PROOF_PROTECTED'):
            self.candidate(scope_for(0))
        candidate, _ = self.candidate(scope_for(1))
        git(self.repo,'checkout','--quiet','--detach',candidate)
        updated, lineage = S.read_affine_ordinary_daily_series(root, provider=C.VENDOR, symbol='AAA',
                                                              asset_class='stocks', identity_effective_from=None)
        self.assertEqual(updated,[old[0],dict(old[1],high=13.0)])
        self.assertEqual(lineage[:-1],segments)
        self.assertEqual((root/relative).read_bytes(),packet)
        self.assertEqual(S.row_local_source_volume_dates(
            updated, lineage, symbol='AAA', read_packet=lambda name:(root/name).read_bytes()),prior)

    def test_native_date_and_exact_content_address_are_enforced(self):
        retained = self.native_retained(execution_day='2026-11-24')
        scope = replace(self.scope, retained=retained, comparator=self.qualified_independent())
        with self.assertRaisesRegex(C.CorrectionCandidateError, 'DATE_NOT_ACTIVE_OR_CORROBORATED'):
            self.candidate(scope)
        p = self.evidence / retained.path
        p.write_bytes(p.read_bytes() + b'\n')
        git(self.evidence, 'add', retained.path); git(self.evidence, 'commit', '-qm', 'wrong digest path')
        commit = git(self.evidence, 'rev-parse', 'HEAD').decode()
        wrong = replace(retained, commit=commit,
                        blob_sha=git(self.evidence,'rev-parse',commit+':'+retained.path).decode())
        with self.assertRaisesRegex(C.CorrectionCandidateError, 'NATIVE_PACKET_MISMATCH'):
            self.candidate(replace(scope, retained=wrong))

    def test_signed_native_owner_scope_and_failure_paths(self):
        import base64
        from datetime import datetime, timezone
        from unittest.mock import patch
        from scripts import reviewed_daily_price_correction_owner as A
        from scripts import reviewed_daily_price_correction_dispatch as D
        from scripts import retained_price_only_source_trust as T
        from scripts.ordinary_retained_hosted_jobs import private_signer
        from test_scheduled_retained_close import OPENSSL

        pem = bytes.fromhex('302e020100300506032b657004220420'
            '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60')
        pub = 'MCowBQYDK2VwAyEA11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo='
        sign = private_signer(base64.b64encode(pem), pub, openssl=OPENSSL)
        compute = self.repo.parent / 'compute'
        compute.mkdir()
        git(compute, 'init', '-q')
        git(compute, 'commit', '--allow-empty', '-qm', 'unenrolled')
        no_trust = git(compute, 'rev-parse', 'HEAD').decode()
        trust = compute / A.TRUST
        trust.parent.mkdir()
        trust.write_bytes(S.canonical_bytes(dict(schema_version=1, purpose=A.PURPOSE,
                                                  issuer='fixture_owner', public_key_der=pub)))
        git(compute, 'add', A.TRUST)
        git(compute, 'commit', '-qm', 'synthetic scoped trust')
        pin = git(compute, 'rev-parse', 'HEAD').decode()
        scope = replace(self.scope, retained=self.native_retained(), comparator=self.qualified_independent())
        permits = compute.parent / 'permits'
        permits.mkdir()
        git(permits, 'init', '-q')
        (permits / A.PERMIT).parent.mkdir()

        def signed_permit(*, domain=A.DOMAIN, **overrides):
            doc = A.payload_fields(scope, pin) | dict(not_before='2026-11-25T12:00:00Z',
                expires_at='2026-11-25T12:30:00Z', issuer='fixture_owner') | overrides
            raw = S.canonical_bytes(doc)
            (permits/A.PERMIT).write_bytes(raw)
            (permits/A.SIGNATURE).write_bytes(sign(domain+raw))
            git(permits, 'add', A.PERMIT, A.SIGNATURE)
            git(permits, 'commit', '-qm', 'synthetic owner permit')
            commit = git(permits, 'rev-parse', 'HEAD').decode()
            return A.SignedPermit(commit, *(
                git(permits, 'rev-parse', commit+':'+path).decode() for path in (A.PERMIT,A.SIGNATURE)))

        def prepare(permit, **overrides):
            args = dict(compute_sha=pin, scope=scope, permit=permit,
                        now=datetime(2026,11,25,12,6,tzinfo=timezone.utc)) | overrides
            return A.prepare_signed(self.repo, self.evidence, permits, compute, **args)

        good = signed_permit()
        with patch.object(T, 'OPENSSL', OPENSSL):
            candidate, manifest = prepare(good)
            self.assertEqual(C.verify_candidate(self.repo, self.evidence, scope, candidate,
                                               authenticate=lambda s: s == scope), manifest)
            for bad, overrides, reason in [
                (good, {'compute_sha': no_trust}, 'TRUST_NOT_ENROLLED'),
                (good, {'now': datetime(2026,11,25,12,30,tzinfo=timezone.utc)}, 'PERMIT_EXPIRED'),
                (good, {'scope': replace(scope, request_id='changed')}, 'PERMIT_SCOPE_CHANGED'),
                (signed_permit(domain=b'OTHER-NARROW-PERMIT\x00'), {}, 'PERMIT_INVALID'),
                (signed_permit(store_repository_id=1), {}, 'PERMIT_SCOPE_CHANGED'),
            ]:
                with self.subTest(reason=reason), self.assertRaisesRegex(C.CorrectionCandidateError, reason):
                    prepare(bad, **overrides)
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD').decode(), self.base)
        self.assertEqual(git(self.repo, 'status', '--porcelain'), b'')

        # Reuse the signed scope in the hosted dispatcher's actual Git path.
        # Both repositories, origin, trust and signed evidence are synthetic.
        from scripts import retained_price_only_slots as transport
        from scripts import reconcile_retained_soxx_dispatch as hosted
        bare = self.local_transport()
        git(self.repo, 'push', 'origin', self.base+':'+transport.TAG+self.base)
        for ev in (scope.retained, scope.comparator):
            git(self.repo, 'fetch', '-q', str(self.evidence), ev.commit)
            git(self.repo, 'push', 'origin', ev.commit+':'+D.ARCHIVE+ev.commit)
        raw = git(permits, 'show', good.commit+':'+A.PERMIT)
        sig = subprocess.check_output(['git','-C',str(permits),'show',good.commit+':'+A.SIGNATURE])
        body = dict(schema_version=1, kind=D.KIND, workflow_ref=hosted.WORKFLOW_REF,
                    compute_sha=pin, store_repository_id=A.STORE_ID, store_base=self.base,
                    salt='1'*64, permit_blob=S.git_blob_sha_bytes(raw),
                    signature_blob=S.git_blob_sha_bytes(sig), revisions_blob=S.git_blob_sha_bytes(scope.revisions))
        dispatch_raw = S.canonical_bytes(body)
        commitment = hashlib.sha256(D.DOMAIN+dispatch_raw).hexdigest()
        receipt = transport._commit(self.repo, self.base, {D.RECEIPT:dispatch_raw,A.PERMIT:raw,
                                                            A.SIGNATURE:sig,D.REVISIONS:scope.revisions})
        receipt_ref = D.LANE+pin+'/'+commitment
        git(self.repo, 'push', 'origin', receipt+':'+receipt_ref)
        current = lambda: datetime(2026,11,25,12,6,tzinfo=timezone.utc)
        exact_scope, exact_permit, valid = D.read_bound(self.repo,pin,commitment,receipt)
        self.assertEqual(exact_scope,scope)
        self.assertEqual(exact_permit.commit,receipt)
        args = dict(run_id='12345', compute_current=lambda:True, clock=current)
        with patch.object(T,'OPENSSL',OPENSSL):
            result = D.publish_bound(compute,self.repo,pin,receipt_ref,receipt,scope,exact_permit,valid,**args)
            self.assertEqual(git(bare,'rev-parse','refs/heads/main').decode(),result)
            self.assertEqual(git(bare,'rev-parse',transport.TAG+result).decode(),result)
            self.assertEqual(len(git(bare,'for-each-ref','--format=%(refname)',D.CLAIM).splitlines()),1)
            with self.assertRaises(transport.Hold):
                D.publish_bound(compute,self.repo,pin,receipt_ref,receipt,scope,exact_permit,valid,**args)
        self.assertEqual(git(bare,'rev-parse','refs/heads/main').decode(),result)

    def candidate(self, scope=None):
        return C.prepare_candidate(self.repo, self.evidence, scope or self.scope,
                                   authenticate=lambda s: s == (scope or self.scope))

    def test_real_git_candidate_preserves_preimages_volume_and_base_ref(self):
        candidate, manifest = self.candidate()
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD').decode(),self.base)
        self.assertEqual(git(self.repo, 'status','--porcelain'), b'')
        self.assertEqual(C.verify_candidate(self.repo,self.evidence,self.scope,candidate,
                                           authenticate=lambda s: s==self.scope), manifest)
        before = json.loads(git(self.repo,'show',self.base+':'+self.active))
        after = json.loads(git(self.repo,'show',candidate+':'+self.active))
        self.assertEqual(after['records'],[dict(before['records'][0],high=13.0)])
        self.assertEqual(git(self.repo,'show',candidate+':'+self.series+'000000.json'),
                         git(self.repo,'show',self.base+':'+self.series+'000000.json'))
        paths = git(self.repo,'diff','--name-only',self.base,candidate).decode().splitlines()
        self.assertEqual(len(paths), 6)
        archive = next(p for p in paths if '/recovery/' in p and p.endswith('000002.json'))
        self.assertEqual(git(self.repo,'show',candidate+':'+archive),
                         git(self.repo,'show',self.base+':'+self.active))

    def test_scope_must_be_authenticated(self):
        with self.assertRaisesRegex(C.CorrectionCandidateError,'AUTHORITY_NOT_VERIFIED'):
            C.prepare_candidate(self.repo,self.evidence,self.scope,authenticate=lambda _: False)

    def test_comparison_and_preimage_fail_before_mutation(self):
        bad = self.evidence_source('sp_global_market_intelligence',[bar('2026-11-24',high=12.9)])
        for scope,reason in [(replace(self.scope,comparator=bad),'COMPARATOR_PRICE_MISMATCH'),
                             (replace(self.scope,active_shard_blob_sha='1'*40),'INDEX_COVERAGE_INVALID'),
                             (replace(self.scope,comparator=self.scope.retained),'INDEPENDENT_SOURCE_REQUIRED')]:
            with self.subTest(reason=reason), self.assertRaisesRegex(C.CorrectionCandidateError,reason):
                self.candidate(scope)
        self.assertEqual(git(self.repo,'status','--porcelain'), b'')
        self.assertEqual(git(self.repo,'rev-parse','HEAD').decode(),self.base)

    def test_reviewed_candidate_cannot_silently_use_corporate_basis(self):
        catalog = self.repo / C.ROOT / 'series-active/daily/twelve_data_basic/AAA.json'
        catalog.parent.mkdir(parents=True)
        catalog.write_text('{}')
        git(self.repo,'add','.');git(self.repo,'commit','-qm','catalog selected')
        with self.assertRaisesRegex(C.CorrectionCandidateError,'VERSIONED_BASIS_FORBIDDEN'):
            self.candidate(replace(self.scope,store_base=git(self.repo,'rev-parse','HEAD').decode()))

    def test_unrelated_or_tampered_commit_rejected(self):
        candidate,_ = self.candidate()
        git(self.repo, 'checkout', '--detach', candidate)
        (self.repo / 'outside.json').write_text('{}')
        git(self.repo,'add','.'); git(self.repo,'commit','--amend','--no-edit')
        wrong = git(self.repo,'rev-parse','HEAD').decode()
        with self.assertRaisesRegex(C.CorrectionCandidateError,'CANDIDATE_SCOPE_CHANGED'):
            C.verify_candidate(self.repo,self.evidence,self.scope,wrong,authenticate=lambda _:True)

    def test_local_staging_ref_exact_cas_never_updates_main(self):
        candidate,manifest = self.candidate()
        review_ref = 'refs/reviewed-price-correction/' + self.scope.request_id
        with self.assertRaisesRegex(C.CorrectionCandidateError,'LOCAL_REVIEW_REF_CAS_FAILED'):
            C.install_local_candidate(self.repo,self.evidence,self.scope,candidate,authenticate=lambda s:s==self.scope)
        git(self.repo,'update-ref',review_ref,self.base)
        self.assertEqual(C.install_local_candidate(self.repo,self.evidence,self.scope,candidate,
                                                   authenticate=lambda s:s==self.scope),
                         (review_ref,manifest))
        self.assertEqual(git(self.repo,'rev-parse',review_ref).decode(),candidate)
        self.assertEqual(git(self.repo,'rev-parse','HEAD').decode(),self.base)
        with self.assertRaisesRegex(C.CorrectionCandidateError,'LOCAL_REVIEW_REF_CAS_FAILED'):
            C.install_local_candidate(self.repo,self.evidence,self.scope,candidate,authenticate=lambda s:s==self.scope)

    def test_invalid_comparator_and_unapproved_overlap_are_rejected(self):
        broken = self.evidence_source('sp_global_market_intelligence',[bar('2026-11-24',high=13.0,low=14.0)])
        with self.assertRaisesRegex(C.CorrectionCandidateError,'COMPARATOR_PRICE_INVALID'):
            self.candidate(replace(self.scope,comparator=broken))
        revised = [dict(row) for row in self.retained]
        revised[0]['close'] = 10.5
        pinned = self.evidence_source('twelve_data',revised)
        with self.assertRaisesRegex(P.CorrectionError,'unreviewed price revision'):
            self.candidate(replace(self.scope,retained=pinned))

    def local_transport(self):
        bare = self.repo.parent / 'synthetic-local-origin.git'
        bare.mkdir()
        git(bare, 'init', '--bare', '-q')
        git(self.repo, 'remote', 'add', 'origin', str(bare))
        git(self.repo, 'push', 'origin', self.base + ':refs/heads/main')
        return bare

    def test_shared_publisher_accepts_exact_candidate_and_authentic_store_reader(self):
        bare = self.local_transport()
        candidate,manifest = self.candidate()
        git(self.repo,'checkout','--quiet','--detach',candidate)
        self.assertEqual(C.verify_candidate(self.repo,self.evidence,self.scope,candidate,
                                           authenticate=lambda s: s==self.scope),manifest)
        verify_exact_output_closure(self.repo,self.base,candidate,manifest)
        result = push_exact(self.repo,self.base,candidate,attempts=1)
        self.assertEqual(result['status'],'store_push_verified')
        self.assertEqual(result['push_attempts'],1)
        receipt = verify_publication(self.repo,candidate,required_manifest=manifest)
        self.assertEqual(receipt['status'],'durability_verified')
        self.assertEqual(receipt['verified_changed_paths'],6)
        self.assertEqual(len(receipt['verified_required_outputs']),5)
        self.assertEqual(git(bare,'rev-parse','refs/tags/market-data-read/'+candidate).decode(),candidate)
        self.assertEqual(S.read_daily_series(self.repo/C.ROOT,provider=C.VENDOR,symbol='AAA'),
                         self.rows[:-1]+[dict(self.rows[-1],high=13.0)])

    def test_shared_publisher_does_not_write_after_concurrent_main_advances(self):
        bare = self.local_transport()
        candidate,manifest = self.candidate()
        tree = git(self.repo,'rev-parse',self.base+'^{tree}').decode()
        concurrent = git(self.repo,'commit-tree',tree,'-p',self.base,'-m','external advancement').decode()
        git(self.repo,'push','origin',concurrent+':refs/heads/main')
        git(self.repo,'checkout','--quiet','--detach',candidate)
        verify_exact_output_closure(self.repo,self.base,candidate,manifest)
        with self.assertRaisesRegex(StorePushError,'STORE_REMOTE_MAIN_ADVANCED'):
            push_exact(self.repo,self.base,candidate,attempts=1)
        self.assertEqual(git(bare,'rev-parse','refs/heads/main').decode(),concurrent)
        self.assertEqual(git(bare,'for-each-ref','--format=%(refname)','refs/tags'),b'')
