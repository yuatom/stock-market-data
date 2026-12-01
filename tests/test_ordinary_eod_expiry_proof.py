"""Durable expiry proof requires exact original and only the expected file."""
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from scripts import private_writer_single_request as W
from scripts import retained_price_only_slots as S

def run():
    with TemporaryDirectory() as temp:
        repo=Path(temp)
        S.val(repo,'init','-q','-b','main')
        day='2026-11-30'
        pin='a'*40
        raw=S.encode(dict(schema_version=1,identity=dict(route=W._ORDINARY_ROUTE,request_day=day,
            request_id='previous-session'),payload_sha=pin,run_id='902',
            ordinary_occurrence=dict(entrypoint='schedule',target_session='2026-11-27')))
        original=S._commit(repo,None,{'request.json':raw})
        kwargs=dict(accounting_day=day,run_id='902',payload_sha=pin,parent=original)
        def proof(instant):
            return W.ordinary_schedule_boundary_bytes(raw,observed=datetime.fromisoformat(instant),**kwargs)
        expired=proof('2026-11-30T12:25:00+00:00')
        started=proof('2026-11-30T12:24:59+00:00')
        commits=[S._commit(repo,original,files) for files in (
            {'ordinary-eod-boundary.json':expired},
            {'ordinary-eod-boundary.json':started},
            {'ordinary-eod-boundary.json':expired,'unexpected.json':b'{}'},
            {'ordinary-eod-boundary.json':expired,'request.json':b'{}'},
        )]
        def check(c, observed='2026-11-30T12:35:00+00:00', **overrides):
            return W.verify_expired_ordinary_claim(repo,c,**(dict(accounting_day=day,run_id='902',
                payload_sha=pin,now=datetime.fromisoformat(observed))|overrides))
        assert check(commits[0])==original
        for bad in commits[1:] + [original]:
            assert check(bad) is None
        assert check(commits[0],run_id='903') is None
        assert check(commits[0],payload_sha='c'*40) is None
        assert check(commits[0],observed='2026-11-30T12:24:59+00:00') is None
        assert check(commits[0],observed='2026-12-01T12:35:00+00:00') is None
        # The same authenticated schedule reached its last guard before collection.
        # Its previous launch permission alone is never a reason to replay.
        sealed = S._commit(repo,commits[1],{'ordinary-eod-pre-request-stop.json':expired})
        assert check(sealed)==original
        bad_parent = S._commit(repo,commits[0],{'ordinary-eod-pre-request-stop.json':expired})
        assert check(bad_parent) is None
        bad_stop = S._commit(repo,commits[1],{'ordinary-eod-pre-request-stop.json':started})
        assert check(bad_stop) is None

        remote=repo/'remote';remote.mkdir()
        S.val(remote,'init','-q','--bare','-b','main')
        S.val(repo,'remote','add','origin',str(remote))
        ref=W._request_ref(W._ORDINARY_ROUTE,day,'previous-session',frozenset({W._ORDINARY_ROUTE}))
        S.val(repo,'push','-q','origin',f'{commits[0]}:{ref}')
        def takeover(*, verified=True, authority=True):
            return W.take_expired_ordinary_claim(repo,commits[0],accounting_day=day,
                previous_run_id='902',previous_payload_sha=pin,new_run_id='904',
                new_payload_sha='d'*40,now=datetime.fromisoformat('2026-11-30T12:35:00+00:00'),
                verify_original=lambda:verified,authority=lambda:authority)
        assert takeover(verified=False)=='held'
        assert takeover(authority=False)=='held'
        assert S.remote(repo,ref)==commits[0]
        assert takeover()=='reserved'
        taken=S.remote(repo,ref)
        assert S.parse(S.read(repo,taken,'request.json'))['ordinary_occurrence']['entrypoint']=='pre_sibling'
        assert S.val(repo,'rev-list','--parents','-n1',taken).split()==[taken,commits[0]]
        assert takeover()=='held'
        assert S.remote(repo,ref)==taken

def test_ordinary_eod_expiry_proof():
    from unittest.mock import patch
    with patch.dict(os.environ, {'GIT_AUTHOR_NAME':'Local Fixture','GIT_COMMITTER_NAME':'Local Fixture',
          'GIT_AUTHOR_EMAIL':'fixture@example.invalid','GIT_COMMITTER_EMAIL':'fixture@example.invalid'}):
        run()


if __name__=='__main__':
    os.environ.update(GIT_AUTHOR_NAME='Local Fixture',GIT_COMMITTER_NAME='Local Fixture',
      GIT_AUTHOR_EMAIL='fixture@example.invalid',GIT_COMMITTER_EMAIL='fixture@example.invalid')
    run()
    print('PASS: expired original and seven refusal cases with real Git objects')
