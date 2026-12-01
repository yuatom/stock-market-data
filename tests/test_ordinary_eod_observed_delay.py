"""Regression for the observed late GitHub delivery, not a live workflow call."""
from datetime import datetime
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import types

# The fixture import uses pytest decorators, but this standalone runner needs no install.
if __name__ == '__main__':
    sys.modules.setdefault('pytest', types.SimpleNamespace(fixture=lambda fn:fn,
        mark=types.SimpleNamespace(parametrize=lambda *a,**kw:lambda fn:fn)))

from test_ordinary_eod_schedule_admission import scenario, refs
from test_ordinary_eod_occurrence import make_test_repos
from scripts.ordinary_eod_schedule_admission import admit, finish_admitted_boundary

def run():
    with TemporaryDirectory() as tmp:
        path=Path(tmp)
        clients=make_test_repos(path)
        kwargs=scenario(path,clients,created='01:26:32',receive_day='2026-12-01')
        kwargs['clock']=lambda:datetime.fromisoformat('2026-12-01T01:26:54+00:00')
        before=refs(clients[0])
        decision=admit(**kwargs)
        assert decision=='reserved_late'
        assert finish_admitted_boundary(kwargs,decision)=='started_late'
        after=refs(clients[0])
        assert len(after)==len(before)+1
        assert admit(**kwargs)=='existing'
        assert refs(clients[0])==after

def test_ordinary_eod_observed_delay():
    from unittest.mock import patch
    with patch.dict(os.environ, {'GIT_AUTHOR_NAME':'Local Fixture','GIT_COMMITTER_NAME':'Local Fixture',
          'GIT_AUTHOR_EMAIL':'fixture@example.invalid','GIT_COMMITTER_EMAIL':'fixture@example.invalid'}):
        run()


if __name__ == '__main__':
    os.environ.update(GIT_AUTHOR_NAME='Local Fixture',GIT_COMMITTER_NAME='Local Fixture',
                      GIT_AUTHOR_EMAIL='fixture@example.invalid',GIT_COMMITTER_EMAIL='fixture@example.invalid')
    run()
    print('PASS: observed late schedule delivery can claim once without PRE and cannot repeat')
