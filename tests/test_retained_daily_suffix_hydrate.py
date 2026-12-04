import subprocess
import pytest
from scripts import retained_daily_suffix_hydrate as h


def test_literal_regular_exact_git_delta(tmp_path):
    def git(*args):
        return subprocess.check_output(['git','-C',str(tmp_path),'-c','user.name=Fixture','-c',
          'user.email=fixture@example.invalid','-c','commit.gpgsign=false',*args]).decode().strip()
    git('init','-q')
    rel='data/market-data/source.json'
    p=tmp_path/rel
    p.parent.mkdir(parents=True)
    p.write_bytes(b'{}\n')
    git('add','.')
    git('commit','-qm','base')
    base=git('rev-parse','HEAD')
    p.write_bytes(b'{"x":1}\n')
    git('commit','-qam','next')
    tip=git('rev-parse','HEAD')
    sha=git('rev-parse',tip+':'+rel)
    assert h.changes(tmp_path,base,tip)==[dict(filename=rel,sha=sha,status='modified')]
    assert h.read_blob(tmp_path,tip,rel)==dict(path=rel,sha=sha,body='{"x":1}\n')
    with pytest.raises(ValueError): h.read_blob(tmp_path,tip,'../source.json')
    (tmp_path/'plain.txt').write_text('outside')
    git('add','.')
    git('commit','-qm','outside')
    with pytest.raises(ValueError): h.changes(tmp_path,base,git('rev-parse','HEAD'))
