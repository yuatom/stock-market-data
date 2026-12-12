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

def test_one_identical_ref_read_after_transport_only():
    ref='refs/tags/market-data-read/'+'a'*40
    success=subprocess.CompletedProcess([],0,('a'*40+'\t'+ref+'\n').encode(),b'')
    calls=[]
    def transient(*args,**kwargs):
        calls.append(args)
        if len(calls)==1:
            return subprocess.CompletedProcess([],1,b'',b'fatal: connection reset')
        return success
    assert h.read_ref('.',ref,run=transient)=='a'*40
    assert len(calls)==2 and calls[0]==calls[1]
    calls.clear()
    def forbidden(*args,**kwargs):
        calls.append(args)
        return subprocess.CompletedProcess([],1,b'',b'fatal: 403 forbidden')
    with pytest.raises(h.O.Hold): h.read_ref('.',ref,run=forbidden)
    assert len(calls)==1
    assert h.read_ref('.',ref,run=lambda *a,**k:subprocess.CompletedProcess([],0,b'',b'')) is None


def test_read_metadata_only_retry_same_literal_path():
    calls=[]
    def raw(method,path):
        calls.append((method,path))
        return (502,b'bad gateway') if len(calls)==1 else (200,b'{}')
    assert h.get_metadata('GET','/example',request=raw)==(200,b'{}')
    assert calls==[('GET','/example')]*2
    with pytest.raises(ValueError): h.get_metadata('POST','/example',request=raw)
    assert len(calls)==2
