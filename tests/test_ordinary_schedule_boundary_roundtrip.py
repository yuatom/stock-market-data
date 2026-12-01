"""Real Git roundtrip from the admitted scheduled identity to its boundary."""
from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import types
import sys

if __name__ == '__main__':
    sys.modules.setdefault('pytest',types.SimpleNamespace(fixture=lambda fn:fn,
        mark=types.SimpleNamespace(parametrize=lambda *a,**kw:lambda fn:fn)))
from test_ordinary_eod_schedule_admission import DAY, PIN, RUN, scenario, refs
from test_ordinary_eod_occurrence import make_test_repos
from scripts.ordinary_eod_schedule_admission import admit, record_boundary, finish_admitted_boundary, seal_pre_request_stop
from scripts import private_writer_single_request as W
from scripts.ordinary_eod_pre_catchup import admit as admit_pre

def time(text):
    return datetime.fromisoformat(DAY+'T'+text+'+00:00')

def run():
    with TemporaryDirectory() as tmp:
        path=Path(tmp)
        clients=make_test_repos(path)
        opts=scenario(path,clients,current='12:24:59')
        before=set(refs(clients[0]))
        assert admit(**opts)=='reserved'
        raw, = set(refs(clients[0]))-before
        ref, parent=raw.split()
        opts['clock']=lambda: time('12:25:00')
        assert record_boundary(**opts, expected=parent)=='expired_before_request'
        actual=W.git_store.remote(clients[1],ref)
        assert actual!=parent
        assert W.verify_expired_ordinary_claim(clients[1],actual,accounting_day=DAY,
            run_id=RUN,payload_sha=PIN,now=time('12:25:01'))==parent
        assert record_boundary(**opts, expected=parent)=='held'

        pre=clients[2]
        W.git_store.val(pre,'fetch','-q','--no-tags','origin','main')
        marker={'accounting_day':DAY,'target_session':'2026-11-27','run_id':'904','compute_pin':PIN,
                'origin':{'control_sha':'d'*40}}
        def fallback(verify):
            return admit_pre(store=pre,base=opts['base'],marker=marker,run_id='904',
                clock=lambda:time('12:35:00'),universe=opts['universe'],config=opts['config'],
                verify_origin=lambda:True,verify_schedule=verify)
        assert fallback(lambda *args:False)=='held'
        assert fallback(lambda run,pin,checked: (run,pin,checked)==(RUN,PIN,time('12:25:00')))=='reserved'
        assert W.git_store.remote(pre,ref)!=actual
        assert fallback(lambda *args:True)=='held'

    with TemporaryDirectory() as tmp:
        path=Path(tmp)
        clients=make_test_repos(path)
        opts=scenario(path,clients,current='12:24:59')
        before=set(refs(clients[0]))
        current=['12:24:59']
        opts['clock']=lambda: time(current[0])
        git=W.git_store.git
        def cross_cutoff(*args,**kwargs):
            result=git(*args,**kwargs)
            if args[1]=='push':
                current[0]='12:25:00'
            return result
        with patch.object(W.git_store,'git',side_effect=cross_cutoff):
            assert admit(**opts)=='reserved_for_expiry'
        raw, = set(refs(clients[0]))-before
        ref,parent=raw.split()
        assert finish_admitted_boundary(opts,'reserved_for_expiry')=='expired_before_request'
        assert finish_admitted_boundary(opts,'unverified')=='held'
        assert finish_admitted_boundary(opts,'reserved_for_expiry')=='held'
        assert W.git_store.remote(clients[1],ref)!=parent

    with TemporaryDirectory() as tmp:
        path=Path(tmp)
        clients=make_test_repos(path)
        opts=scenario(path,clients,current='12:24:59')
        assert finish_admitted_boundary(opts,admit(**opts))=='started'
        ref=W._request_ref(W._ORDINARY_ROUTE,DAY,'previous-session',frozenset({W._ORDINARY_ROUTE}))
        prepared=W.git_store.remote(clients[1],ref)
        assert seal_pre_request_stop(opts)=='held'
        assert W.git_store.remote(clients[1],ref)==prepared
        opts['clock']=lambda:time('12:25:00')
        assert seal_pre_request_stop(opts)=='expired_before_request'
        sealed=W.git_store.remote(clients[1],ref)
        assert W.verify_expired_ordinary_claim(clients[1],sealed,accounting_day=DAY,
            run_id=RUN,payload_sha=PIN,now=time('12:25:00'))
        assert seal_pre_request_stop(opts)=='held'

    for lose_ack in (False,True):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)
            clients=make_test_repos(path)
            opts=scenario(path,clients,current='12:24:59')
            assert admit(**opts)=='reserved'
            ref=W._request_ref(W._ORDINARY_ROUTE,DAY,'previous-session',frozenset({W._ORDINARY_ROUTE}))
            current=['12:24:59']
            opts['clock']=lambda:time(current[0])
            git=W.git_store.git
            def cross_start_ack(*args,**kwargs):
                result=git(*args,**kwargs)
                if args[1]=='push' and current[0]=='12:24:59':
                    current[0]='12:25:00'
                    if lose_ack:
                        return type(result)(result.args,1,b'',b'ack lost')
                return result
            with patch.object(W.git_store,'git',side_effect=cross_start_ack):
                result=finish_admitted_boundary(opts,'reserved')
            current_oid=W.git_store.remote(clients[1],ref)
            verified=W.verify_expired_ordinary_claim(clients[1],current_oid,accounting_day=DAY,
                run_id=RUN,payload_sha=PIN,now=time('12:25:00'))
            assert result==('held' if lose_ack else 'expired_before_request')
            assert bool(verified)==(not lose_ack)

def test_ordinary_schedule_boundary_roundtrip():
    from unittest.mock import patch
    with patch.dict(os.environ, {'GIT_AUTHOR_NAME':'Local Fixture','GIT_COMMITTER_NAME':'Local Fixture',
          'GIT_AUTHOR_EMAIL':'fixture@example.invalid','GIT_COMMITTER_EMAIL':'fixture@example.invalid'}):
        run()


if __name__=='__main__':
    os.environ.update(GIT_AUTHOR_NAME='Local Fixture',GIT_COMMITTER_NAME='Local Fixture',
        GIT_AUTHOR_EMAIL='fixture@example.invalid',GIT_COMMITTER_EMAIL='fixture@example.invalid')
    run()
    print('PASS: actual schedule admission leaves durable no-request expiry at exact cutoff')
