from unittest.mock import patch

import pytest
from scripts import retained_price_only_slots as S
from scripts import retained_regular_ohlc_admission as A

PATHS=('.github/workflows/ordinary-retained-close.yml','config/eodhd-ordinary-iwm-private-use.md')


def controls(repo,parent,*,extra=None,single_parent=False):
    files={p:b'synthetic controls only\n' for p in PATHS}
    side=S._commit(repo,parent,files|(extra or {}))
    h=side if single_parent else S.val(repo,'commit-tree',S.val(repo,'rev-parse',side+'^{tree}'),
                                      '-p',parent,'-p',side,'-m','Review controls bundle')
    proof=dict(kind='retained_store_controls_only_v1',tagged_first_parent=parent,
               control_blobs={p:S.blob(v) for p,v in files.items()})
    return h,proof


@pytest.mark.parametrize('scenario',['valid','unexpected_data','missing_parent_tag','raw_tag_wrong',
                                      'main_drift','blob_drift','arbitrary_untagged'])
def test_controls_transition_requires_exact_single_reviewed_merge_and_tagged_parent(tmp_path,scenario):
    S.val(tmp_path,'init','-qb','main')
    p=S._commit(tmp_path,None,{'data/sample.json':b'unchanged\n'})
    S.val(tmp_path,'update-ref','refs/heads/main',p)
    h,transition=controls(tmp_path,p,extra={'data/sample.json':b'drift\n'} if scenario=='unexpected_data' else None,
                          single_parent=scenario=='arbitrary_untagged')
    refs={S.MAIN:h,S.TAG+p:p}
    if scenario=='missing_parent_tag':refs.pop(S.TAG+p)
    if scenario=='raw_tag_wrong':refs[S.TAG+h]=p
    if scenario=='main_drift':refs[S.MAIN]=p
    if scenario=='blob_drift':transition['control_blobs'][PATHS[0]]='b'*40
    before=S.val(tmp_path,'show-ref')
    with patch.object(S,'remote',side_effect=lambda _,r:refs.get(r)):
        if scenario=='valid':
            A.require_store_origin(tmp_path,h,transition)
        else:
            with pytest.raises((A.AdmissionHold,S.Hold)):
                A.require_store_origin(tmp_path,h,transition)
    assert S.val(tmp_path,'show-ref')==before
