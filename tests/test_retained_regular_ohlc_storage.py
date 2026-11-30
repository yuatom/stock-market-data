import pytest

from scripts import retained_price_only_slots as S
from scripts import retained_regular_ohlc_storage as G
from test_retained_regular_ohlc_preview import DAY, wrapper


def setup_store(repo):
    S.val(repo,'init','-qb','main')
    close='data/market-data/recovery/daily-price-only/v1/ARCX/SPY/regular/as_traded_price_only/'+DAY+'.json'
    native='data/market-data/series/daily/twelve_data_basic/SPY/_index.json'
    base=S._commit(repo,None,{close:b'old close-only\n',native:b'old native\n'})
    S.val(repo,'update-ref','refs/heads/main',base)
    expected={}
    locators=(("SPY","ARCX"),("SOXX","XNMS"))
    for symbol,mic in locators:
        raw=wrapper(symbol,mic)
        path=f'reconciliation-evidence/eodhd/{symbol}/{DAY}/source-export.json'
        proof=S.encode(dict(observations=[dict(trade_date=DAY,source_id='eodhd_eod',
                 raw_path=path,raw_blob=S.blob(raw),raw_sha256=S.sha(raw))]))
        oid=S._commit(repo,base,{path:raw,G.PROOF:proof})
        expected[symbol]=G.Source(commit=oid,raw_blob=S.blob(raw),proof_blob=S.blob(proof))
    return base,expected,(close,native)


def test_real_git_object_bundle_readback_and_idempotence(tmp_path):
    base,sources,existing=setup_store(tmp_path)
    before=S.val(tmp_path,'show-ref')
    clean=G.stage(tmp_path,base,sources)
    assert clean.status=='staged' and clean.commit!=base
    assert S.val(tmp_path,'show-ref')==before
    assert S.val(tmp_path,'rev-parse','HEAD')==base
    assert S.val(tmp_path,'rev-list','--parents','-n1',clean.commit).split()==[clean.commit,base]
    got=G.readback(tmp_path,base,clean.commit,sources)
    assert [p['symbol'] for p in got]==['SOXX','SPY']
    assert all(p['ohlc']==dict(open='509.01',high='511.02',low='508',close='510')
               and p['production_eligible'] is False and not {'volume','close_decimal','official_close'}&set(p)
               for p in got)
    assert all(p['first_known']==dict(status='unverified',at=None,evidence_ref=None) for p in got)
    assert all(S.read(tmp_path,base,p)==S.read(tmp_path,clean.commit,p) for p in existing)
    manifest=S.parse(S.read(tmp_path,clean.commit,G.MANIFEST))
    assert manifest['stage']=='retained_regular_ohlc_staging'
    assert [x['symbol'] for x in manifest['source_bindings']]==['SOXX','SPY']
    assert all(x['path'].startswith('recovery/staging/') for x in manifest['required_outputs'])
    assert G.stage(tmp_path,clean.commit,sources).status=='already_staged'
    assert G.stage(tmp_path,clean.commit,sources).commit==clean.commit
    assert S.val(tmp_path,'show-ref')==before


def test_partial_and_conflicting_records_hold_without_ref_change(tmp_path):
    base,sources,_=setup_store(tmp_path)
    clean=G.stage(tmp_path,base,sources)
    p=G.record_path('SPY')
    good=S.read(tmp_path,clean.commit,p)
    m=G.MANIFEST
    for entries in ({p:good},{p:b'bad'},{m:S.read(tmp_path,clean.commit,m)}):
        competing=S._commit(tmp_path,base,entries)
        with pytest.raises(G.StagingHold):
            G.stage(tmp_path,competing,sources)
    assert S.val(tmp_path,'rev-parse','HEAD')==base


def test_missing_or_misbound_sources_and_extra_candidate_changes_refused(tmp_path):
    from dataclasses import replace

    base,sources,old=setup_store(tmp_path)
    clean=G.stage(tmp_path,base,sources)
    for faulty in ({'SPY':sources['SPY']},
                   sources|{'SPY':replace(sources['SPY'],commit='a'*40)},
                   sources|{'SPY':replace(sources['SPY'],raw_blob='b'*40)},
                   sources|{'SPY':replace(sources['SPY'],proof_blob='b'*40)},
                   sources|{'SPY':sources['SOXX']}):
        with pytest.raises(G.StagingHold):
            G.stage(tmp_path,base,faulty)
    files={path:S.read(tmp_path,clean.commit,path) for path in (G.MANIFEST,G.record_path('SPY'),G.record_path('SOXX'))}
    forged=S._commit(tmp_path,base,files|{old[0]:b'modified close'})
    with pytest.raises(G.StagingHold):
        G.readback(tmp_path,base,forged,sources)
    # A forged new timestamp is not accepted even when the candidate's own
    # rewritten manifest correctly hashes its altered embedded evidence.
    path=G.record_path('SPY')
    fake=S.encode(S.parse(files[path])|{'first_known':dict(status='verified',at='2026-11-27T18:15:00Z',
                                                        evidence_ref={'commit':sources['SPY'].commit})})
    manifest=S.parse(files[G.MANIFEST])
    for ref in manifest['required_outputs']:
        if S.ROOT+ref['path']==path:
            ref['blob_sha']=S.blob(fake)
    bad_time=S._commit(tmp_path,base,files|{path:fake,G.MANIFEST:S.encode(manifest)})
    with pytest.raises(G.StagingHold):
        G.readback(tmp_path,base,bad_time,sources)
    assert S.val(tmp_path,'rev-parse','HEAD')==base


@pytest.mark.parametrize('symbol,other',[('SPY','SOXX'),('SOXX','SPY')])
@pytest.mark.parametrize('other_state',['absent','conflicting'])
def test_independent_item_never_reads_or_changes_optional_sibling(tmp_path, symbol, other, other_state):
    from unittest.mock import patch

    base,sources,legacy=setup_store(tmp_path)
    if other_state=='conflicting':
        sibling={G.record_path(other):b'other conflict',G.symbol_manifest_path(other):b'other manifest conflict'}
        base=S._commit(tmp_path,base,sibling)
    before=S.val(tmp_path,'show-ref')
    real=S.read
    def only_my_bytes(repo,commit,path):
        assert other not in path, 'independent route touched the optional sibling'
        return real(repo,commit,path)
    with patch.object(S,'read',side_effect=only_my_bytes):
        item=G.stage_symbol(tmp_path,base,symbol,sources[symbol])
        assert item.status=='staged'
        assert item.manifest==G.symbol_manifest_path(symbol)
        assert G.readback_symbol(tmp_path,base,item.commit,symbol,sources[symbol])['symbol']==symbol
        assert G.stage_symbol(tmp_path,item.commit,symbol,sources[symbol]).status=='already_staged'
    assert all(S.read(tmp_path,base,p)==S.read(tmp_path,item.commit,p)
               for p in (*legacy,G.record_path(other),G.symbol_manifest_path(other)))
    assert S.val(tmp_path,'show-ref')==before


def test_two_independent_stage_operations_then_verified_group_noop(tmp_path):
    base,sources,legacy=setup_store(tmp_path)
    first=G.stage_symbol(tmp_path,base,'SPY',sources['SPY'])
    second=G.stage_symbol(tmp_path,first.commit,'SOXX',sources['SOXX'])
    assert S.val(tmp_path,'rev-list','--parents','-n1',second.commit).split()==[second.commit,first.commit]
    assert G.readback_symbol(tmp_path,base,first.commit,'SPY',sources['SPY'])['symbol']=='SPY'
    assert G.readback_symbol(tmp_path,first.commit,second.commit,'SOXX',sources['SOXX'])['symbol']=='SOXX'
    assert G.stage_symbol(tmp_path,second.commit,'SPY',sources['SPY']).commit==second.commit
    assert G.stage_symbol(tmp_path,second.commit,'SOXX',sources['SOXX']).commit==second.commit
    grouped=G.stage(tmp_path,second.commit,sources)
    assert grouped.status=='already_staged' and grouped.commit==second.commit and grouped.manifest is None
    assert S.read(tmp_path,second.commit,G.MANIFEST) is None
    assert all(S.read(tmp_path,base,p)==S.read(tmp_path,second.commit,p) for p in legacy)
    assert S.val(tmp_path,'rev-parse','HEAD')==base
