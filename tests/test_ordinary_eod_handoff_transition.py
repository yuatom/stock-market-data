"""The primitive must require an exact current parent and a positive write ACK."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from scripts import retained_price_only_slots as S
from scripts import private_writer_single_request as W

def run():
    with TemporaryDirectory() as d:
        remote, a, b = (Path(d)/i for i in ('remote','a','b'))
        for p in (remote,a,b): p.mkdir()
        S.val(remote,'init','--quiet','--bare','-b','main')
        for p in (a,b):
            S.val(p,'init','--quiet','-b','main')
            S.val(p,'remote','add','origin',str(remote))
        ref=W._request_ref(W._ORDINARY_ROUTE,'2026-11-30','previous-session',frozenset({W._ORDINARY_ROUTE}))
        claim=S._commit(a,None,{'request.json':b'{}'})
        S.val(a,'push','-q','origin',f'{claim}:{ref}')
        child=S._commit(a,claim,{'status.json':b'{"phase":"expired_before_request"}'})
        assert W.advance_ordinary_claim(a,'2026-11-30',claim,child,authority=lambda:False) is False
        assert S.remote(a,ref)==claim
        assert W.advance_ordinary_claim(a,'2026-11-30',claim,child,authority=lambda:True) is True
        assert W.advance_ordinary_claim(a,'2026-11-30',claim,child,authority=lambda:True) is False
        assert S.remote(a,ref)==child
        S.val(b,'fetch','-q','--no-tags','origin',child)
        retry=S._commit(b,child,{'status.json':b'{"phase":"started"}'})
        invalid=S._commit(b,None,{'status.json':b'{}'})
        assert W.advance_ordinary_claim(b,'2026-11-30',child,invalid,authority=lambda:True) is False
        orig=S.git
        def lost_ack(*args,**kwargs):
            result=orig(*args,**kwargs)
            if args[1]=='push':
                return type(result)(result.args,1,b'',b'ack lost')
            return result
        with patch.object(S,'git',side_effect=lost_ack):
            assert W.advance_ordinary_claim(b,'2026-11-30',child,retry,authority=lambda:True) is False
        assert S.remote(b,ref)==retry
        assert W.advance_ordinary_claim(b,'2026-11-30',child,retry,authority=lambda:True) is False

        S.val(a,'fetch','-q','--no-tags','origin',retry)
        left = S._commit(a,retry,{'status.json':b'{"nonce":"left"}'})
        right = S._commit(b,retry,{'status.json':b'{"nonce":"right"}'})
        gate = Barrier(2)
        orig = S.git
        def interleave(*args, **kwargs):
            if args[1] == 'push':
                gate.wait(timeout=6)
            return orig(*args, **kwargs)
        with patch.object(S,'git',side_effect=interleave), ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(W.advance_ordinary_claim, client, '2026-11-30',
                                retry, candidate, authority=lambda:True)
                    for client,candidate in ((a,left),(b,right))]
            answers = [job.result() for job in jobs]
        assert answers.count(True) == 1, answers
        assert S.remote(a,ref)==(left if answers[0] else right)

def test_ordinary_eod_handoff_transition():
    from unittest.mock import patch
    with patch.dict(os.environ, {'GIT_AUTHOR_NAME':'Local Fixture','GIT_COMMITTER_NAME':'Local Fixture',
          'GIT_AUTHOR_EMAIL':'fixture@example.invalid','GIT_COMMITTER_EMAIL':'fixture@example.invalid'}):
        run()


if __name__=='__main__':
    os.environ.update(GIT_AUTHOR_NAME='Local Fixture',GIT_COMMITTER_NAME='Local Fixture',
                      GIT_AUTHOR_EMAIL='fixture@example.invalid',GIT_COMMITTER_EMAIL='fixture@example.invalid')
    run()
    print('PASS: exact parent, deny, positive ACK, replay, unrelated child, lost ACK')
