import pytest
from test_scheduled_retained_close import ACCOUNTING, NOW, fixture, S
from scripts import ordinary_retained_handoff as H


def advance(repo, *, modify_path=None, tag=True):
    if modify_path is None:
        S.val(repo,'commit','-qm','unrelated scheduled write','--allow-empty')
    else:
        (repo/modify_path).write_bytes(b'{}\n')
        S.val(repo,'add',modify_path)
        S.val(repo,'commit','-qm','protected path changed')
    head=S.val(repo,'rev-parse','HEAD')
    S.val(repo,'push','-q','origin','HEAD:refs/heads/main',*([head+':'+S.TAG+head] if tag else []))
    return head


def test_dispatch_retains_original_occurrence_after_unrelated_advance(tmp_path):
    repo,remote,compute,pin,_,original,_,manifest,_=fixture(tmp_path,source_ready=False,hosted_mapping=True)
    event=H.payload('900',ACCOUNTING,pin,original)
    tail=advance(repo)
    result=H.bind_receiver(repo,event,pin,NOW,verify_run=lambda *_:True)
    assert result and result['primary_commit']==original and result['store_head']==tail
    assert result['publication']['durability_ref']==S.TAG+original
    advance(repo,tag=False)
    assert H.bind_receiver(repo,event,pin,NOW,verify_run=lambda *_:True) is None
    advance(repo,modify_path=manifest)
    assert H.bind_receiver(repo,event,pin,NOW,verify_run=lambda *_:True) is None


@pytest.mark.parametrize('effect', ['unrelated','qualified_native','lost_canonical_ack'])
def test_first_publisher_can_use_untouched_durable_head_after_source_custody(tmp_path,effect):
    import base64
    from unittest.mock import patch
    from test_scheduled_retained_close import OPENSSL,BODY,DAY,T,R
    from scripts import ordinary_retained_hosted_jobs as J
    repo,remote,compute,pin,_,original,_,manifest,scope=fixture(tmp_path,source_ready=False,hosted_mapping=True)
    event=H.payload('900',ACCOUNTING,pin,original)
    def jobs():
        return J.Jobs(compute,repo,event,pin,'501',clock=lambda:NOW,verify_run=lambda *_:True)
    ready=jobs().reserve()
    args=tuple(ready[k] for k in ('slot','budget','commitment'))
    signer=J.private_signer(base64.b64encode(bytes.fromhex('302e020100300506032b657004220420'
        '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60')),jobs().grant['public_key_der'],openssl=OPENSSL)
    calls=[]
    def fetch(*args):
        calls.append(args)
        return BODY
    def meter(*args):
        return dict(apiRequests='19',dailyRateLimit='20',apiRequestsDate=ACCOUNTING,extraLimit='0')
    bundle=jobs().sign(*args,token='synthetic',sign=signer,usage=meter,fetch=fetch)
    real_push=S.git
    successor=[]
    canonical_pushes=[]
    def interleave(path,*argv,**kw):
        proc=real_push(path,*argv,**kw)
        if argv[0]=='push' and any(str(x).endswith(':'+jobs_ref) for x in argv):
            if effect=='qualified_native':
                from scripts import market_data_store
                market_data_store.append_daily_bars(repo/S.ROOT,provider='twelve_data_basic',
                    symbol='IWM',asset_class='etf',series_semantics='daily_regular_ohlcv',bars=[
                        dict(trade_date=DAY,open=10,high=12,low=9,close=11,volume=5)])
                S.val(repo,'add',S.ROOT.rstrip('/'))
                S.val(repo,'commit','-qm','independent qualified native target')
                head=S.val(repo,'rev-parse','HEAD')
                S.val(repo,'push','-q','origin','HEAD:refs/heads/main',head+':'+S.TAG+head)
                successor.append(head)
            else:
                successor.append(advance(repo))
        if argv[0]=='push' and any(str(x).endswith(':'+S.MAIN) for x in argv) and '--atomic' in argv:
            canonical_pushes.append(argv)
            if effect=='lost_canonical_ack':
                raise OSError('simulated lost ACK after an actual local Git write')
        return proc
    owner=jobs();jobs_ref=owner.ref
    with patch.object(T,'OPENSSL',OPENSSL),patch.object(R,'current',return_value=NOW),patch.object(S,'git',side_effect=interleave):
        if effect=='qualified_native':
            with pytest.raises(S.Hold):
                owner.publish('acquire',*args,bundle=bundle)
        else:
            expected='published' if effect=='unrelated' else 'unconfirmed_no_retry'
            assert owner.publish('acquire',*args,bundle=bundle)==expected
            with pytest.raises(S.Hold):
                jobs()
    assert len(calls)==len(successor)==1
    if effect=='qualified_native':
        assert canonical_pushes==[] and S.remote(repo,S.slot_key(scope,scheduled=True)) is None
        assert S.remote(repo,S.MAIN)==successor[0]
        return
    assert len(canonical_pushes)==1
    written=S.remote(repo,S.MAIN)
    assert S.val(remote,'rev-parse','main^')==successor[0]
    assert S.remote(repo,S.TAG+written)==written
    claim=S.parse(S.read(remote,S.remote(repo,S.slot_key(scope,scheduled=True)),'claim.json'))
    assert claim['publication_proof']['primary_origin_store_commit']==original
    assert claim['publication_proof']['primary_store_commit']==successor[0]
