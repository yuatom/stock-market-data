import base64
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from scripts import retained_price_only_slots as S
from scripts import retained_regular_ohlc_admission as A
from scripts import retained_regular_ohlc_storage as G
from scripts import retained_price_only_source_trust as T
from scripts.ordinary_retained_hosted_jobs import private_signer
from test_retained_regular_ohlc_storage import setup_store
from test_scheduled_retained_close import OPENSSL

NOW=datetime(2026,11,30,12,5,tzinfo=timezone.utc)
ARCHIVE=A.ARCHIVE_PREFIX+'e'*64
KEY='MCowBQYDK2VwAyEA11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo='
TEST_PKCS8=bytes.fromhex('302e020100300506032b657004220420'
        '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60')


def fixture(tmp, symbol, *, enrolled=True):
    repo,compute=(tmp/x for x in ('store','compute'))
    repo.mkdir();compute.mkdir()
    base,sources,old=setup_store(repo)
    S.val(compute,'init','-qb','main')
    release=S._commit(compute,None,{A.TRUST:S.encode(dict(schema_version=1,kind=A.TRUST_KIND,
        issuer='fixture_owner',public_key_der=KEY))} if enrolled else {})
    S.val(compute,'update-ref','refs/heads/main',release)
    source=sources[symbol]
    item=G.stage_symbol(repo,base,symbol,source)
    staging_manifest=S.read(repo,item.commit,item.manifest)
    permit=dict(schema_version=1,kind=A.PERMIT_KIND,issuer='fixture_owner',symbol=symbol,
        use=A.USE,trade_date=G.DAY,compute_sha=release,expected_store_sha=base,
        staging_base=base,staging_commit=item.commit,staging_manifest_blob=S.blob(staging_manifest),
        source_commit=source.commit,raw_blob=source.raw_blob,source_proof_blob=source.proof_blob,source_archive_ref=ARCHIVE,
        not_before='2026-11-30T12:00:00Z',expires_at='2026-11-30T12:20:00Z')
    sign=private_signer(base64.b64encode(TEST_PKCS8),KEY,openssl=OPENSSL)
    def approve(doc):
        raw=S.encode(doc)
        signature=sign(A.DOMAIN+raw)
        oid=S._commit(repo,None,{A.PERMIT:raw,A.SIG:signature})
        return A.Approval(oid,S.blob(raw),S.blob(signature))
    return repo,compute,release,base,item,source,old,approve,permit


@pytest.mark.parametrize('symbol,other',[('SPY','SOXX'),('SOXX','SPY')])
def test_signed_single_item_actual_no_ref_candidate_and_distinct_claim(tmp_path,symbol,other):
    repo,compute,pin,base,item,source,old,sign,doc=fixture(tmp_path,symbol)
    approval=sign(doc)
    initial=S.val(repo,'show-ref')
    with patch.object(T,'OPENSSL',OPENSSL),patch.object(S,'remote',side_effect=AssertionError('offline plan used remote')):
        held=A.prepare(repo,compute,compute_sha=pin,expected_store_sha=base,staging_base=base,
             staging_commit=item.commit,symbol=symbol,source=source,approval=approval,source_archive_ref=ARCHIVE,now=NOW)
    assert S.val(repo,'show-ref')==initial
    assert S.val(repo,'rev-list','--parents','-n1',held.commit).split()==[held.commit,base]
    assert S.read(repo,held.commit,A.record_path(other)) is None
    assert S.read(repo,held.commit,G.record_path(symbol)) is None
    row=S.parse(S.read(repo,held.commit,A.record_path(symbol)))
    assert row['kind']==A.RECORD_KIND and row['use']==A.USE and row['symbol']==symbol
    assert row['first_known']['status']=='unverified' and row['official_close'] is False
    assert set(row['ohlc'])=={'open','high','low','close'} and 'volume' not in row
    claim=S.parse(S.read(repo,held.claim_commit,'claim.json'))
    assert claim['market_commit']==held.commit and claim['symbol']==symbol
    assert held.claim_ref.startswith(A.CLAIM_PREFIX) and not held.claim_ref.startswith(S.CLAIMS)
    assert all(S.read(repo,held.commit,p)==S.read(repo,base,p) for p in old)


@pytest.mark.parametrize('bad',['unenrolled','purpose','wrong_symbol','wrong_base','wrong_source','stale','unknown'])
def test_old_scalar_or_unapproved_objects_do_not_create_candidate(tmp_path,bad):
    repo,compute,pin,base,item,source,_,sign,doc=fixture(tmp_path,'SPY',enrolled=bad!='unenrolled')
    overrides={'purpose':{'use':'prior_session_close_only'},'wrong_symbol':{'symbol':'SOXX'},
        'wrong_base':{'expected_store_sha':'e'*40},'wrong_source':{'raw_blob':'f'*40},
        'stale':{'expires_at':'2026-11-30T12:04:59Z'}}
    approval=sign(doc|overrides.get(bad,{}))
    if bad=='unknown':
        approval=replace(approval,signature_blob='e'*40)
    initial=S.val(repo,'show-ref')
    with patch.object(T,'OPENSSL',OPENSSL),patch.object(S,'remote',side_effect=AssertionError('remote used')):
        with pytest.raises(A.AdmissionHold):
            A.prepare(repo,compute,compute_sha=pin,expected_store_sha=base,staging_base=base,
                staging_commit=item.commit,symbol='SPY',source=source,approval=approval,source_archive_ref=ARCHIVE,now=NOW)
    assert S.val(repo,'show-ref')==initial


def test_publish_requires_real_guard_and_uses_one_shared_atomic_attempt(tmp_path):

    repo,compute,pin,base,item,source,old,sign,doc=fixture(tmp_path,'SPY')
    args=dict(compute_sha=pin,expected_store_sha=base,staging_base=base,staging_commit=item.commit,
              symbol='SPY',source=source,approval=sign(doc),source_archive_ref=ARCHIVE)
    before=S.val(repo,'show-ref')
    guards=[]
    watches=[]
    def run_guard():
        guards.append(None)
        return True
    def remote(_,ref):
        if ref==ARCHIVE:
            return source.commit
        return base if ref in (S.MAIN,S.TAG+base) else None
    def transport(repo,expected,candidate,files,manifest,claims,before_push):
        exact=list(claims)
        assert len(exact)==1 and exact[0].startswith(A.CLAIM_PREFIX)
        assert expected==base and before_push() is True
        watches.append(candidate)
        raise TimeoutError('inert synthetic uncertainty')
    with patch.object(T,'OPENSSL',OPENSSL),patch.object(S,'remote',side_effect=remote), \
         patch.object(S,'_push_exact_atomic',side_effect=transport) as native:
        with pytest.raises(A.AdmissionHold):
            A.publish(repo,compute,owner_guard=lambda:False,clock=lambda:NOW,readback_only=False,**args)
        native.assert_not_called()
        with pytest.raises(A.AdmissionHold,match='without retry'):
            A.publish(repo,compute,owner_guard=run_guard,clock=lambda:NOW,readback_only=False,**args)
        assert native.call_count==1
    assert len(guards)==2 and len(watches)==1 and S.val(repo,'show-ref')==before


def test_exact_ref_native_lease_and_ack_shape_without_running_any_push(tmp_path):
    from types import SimpleNamespace

    repo,compute,pin,base,item,source,old,sign,doc=fixture(tmp_path,'SOXX')
    with patch.object(T,'OPENSSL',OPENSSL):
        p=A.prepare(repo,compute,compute_sha=pin,expected_store_sha=base,staging_base=base,
             staging_commit=item.commit,symbol='SOXX',source=source,approval=sign(doc),source_archive_ref=ARCHIVE,now=NOW)
    refs={S.MAIN:p.commit,S.TAG+p.commit:p.commit,p.claim_ref:p.claim_commit}
    seen=[]
    before=S.val(repo,'show-ref')
    real_git=S.git
    def remote(_,ref):
        return refs.get(ref) if seen else (base if ref==S.MAIN else None)
    def fake_git(repo,*args,**kwargs):
        if args[0]=='push':
            seen.append(args)
            assert args[:3]==('push','--porcelain','--atomic')
            assert set(args[3:6])=={f'--force-with-lease={r}:{base if r==S.MAIN else S.ZERO}' for r in refs}
            assert args[6]=='origin' and set(args[7:])=={f'{sha}:{r}' for r,sha in refs.items()}
            # This is a captured transport substitute, not an actual Git push.
            return SimpleNamespace(stdout=''.join(f'{" " if r==S.MAIN else "*"}\t{sha}:{r}\tfixture\n'
                                                  for r,sha in refs.items()).encode())
        if args[0]=='fetch':
            return SimpleNamespace(stdout=b'',returncode=0)
        return real_git(repo,*args,**kwargs)
    with patch.object(S,'remote',side_effect=remote),patch.object(S,'git',side_effect=fake_git):
        assert S._push_exact_atomic(repo,base,p.commit,p.files,p.manifest,
            {p.claim_ref:(p.claim_commit,p.claim_raw)},lambda:True)==p.commit
    assert len(seen)==1 and S.val(repo,'show-ref')==before


def test_completed_replay_after_staging_gc_and_permit_expiry_is_read_only(tmp_path):
    repo,compute,pin,base,item,src,_,sign,doc=fixture(tmp_path,'SPY')
    archive=A.ARCHIVE_PREFIX+'e'*64
    approval=sign(doc|{'source_archive_ref':archive})
    args=dict(compute_sha=pin,expected_store_sha=base,staging_base=base,
               staging_commit=item.commit,symbol='SPY',source=src,approval=approval,source_archive_ref=archive)
    with patch.object(T,'OPENSSL',OPENSSL):
        p=A.prepare(repo,compute,now=NOW,**args)
    def remove(oid):
        (repo/'.git'/'objects'/oid[:2]/oid[2:]).unlink()
        assert S.git(repo,'cat-file','-e',oid,allow_fail=True).returncode!=0
    remove(item.commit);remove(approval.commit)
    head=S._commit(repo,p.commit,{'unrelated/later.txt':b'advance\n'})
    refs={S.MAIN:head,S.TAG+head:head,S.TAG+p.commit:p.commit,p.claim_ref:p.claim_commit,archive:src.commit}
    at=datetime(2026,11,30,13,50,tzinfo=timezone.utc)
    before=S.val(repo,'show-ref')
    simple=lambda _,r:refs.get(r)
    with patch.object(T,'OPENSSL',OPENSSL),patch.object(S,'remote',side_effect=simple), \
         patch.object(S,'_push_exact_atomic',side_effect=AssertionError('replay called the transport')):
        r=A.publish(repo,compute,owner_guard=lambda:True,clock=lambda:at,**args)
        assert r.status=='already_published' and r.commit==p.commit
        with pytest.raises(A.AdmissionHold):
            A.publish(repo,compute,owner_guard=lambda:False,clock=lambda:at,readback_only=True,**args)
        with pytest.raises(A.AdmissionHold):
            A.publish(repo,compute,owner_guard=lambda:True,clock=lambda:at,readback_only=True,
                **(args|{'approval':replace(approval,payload_blob='f'*40)}))
        for missing in (p.claim_ref,S.TAG+p.commit,archive):
            orig=refs.pop(missing)
            with pytest.raises(A.AdmissionHold):
                A.publish(repo,compute,owner_guard=lambda:True,clock=lambda:at,readback_only=True,**args)
            refs[missing]=orig
    assert S.val(repo,'show-ref')==before
    data=S.parse(S.read(repo,p.commit,A.record_path('SPY')))
    assert 'staging_commit' not in data and 'staging_manifest_blob' not in data
    assert data['source']['archive_ref']==archive
