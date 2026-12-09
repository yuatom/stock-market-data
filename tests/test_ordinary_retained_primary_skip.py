from unittest.mock import patch

import pytest

from scripts import ordinary_retained_hosted_jobs as J
from test_scheduled_retained_close import ACCOUNTING, NOW, fixture, S


def test_native_daily_present_is_clean_no_backup_skip(tmp_path):
    repo,remote,compute,pin,_,primary,_,_,_=fixture(
        tmp_path,primary_present=True,source_ready=False,hosted_mapping=True)
    event=J.H.payload('900',ACCOUNTING,pin,primary)
    before=S.val(remote,'show-ref')
    output=tmp_path/'gha-output'
    def real_binding(repo,event,pin,**kwargs):
        return NativeJobs(compute,repo,event,pin,'501',clock=lambda:NOW,verify_run=lambda *_:True,**kwargs)
    NativeJobs=J.Jobs
    env={'ORDINARY_RETAINED_ACQUISITION_ENABLED':'true','GITHUB_RUN_ID':'501','GITHUB_OUTPUT':str(output)}
    with patch.object(J.H,'runtime_event',return_value=(compute,repo,event,pin)), \
         patch.object(J,'Jobs',side_effect=lambda *args,**kwargs:real_binding(repo,event,pin,**kwargs)), \
         patch.object(J.L,'prepare',side_effect=AssertionError('must not reserve')), \
         patch.object(J.O,'account_meter',side_effect=AssertionError('must not inspect provider')):
        J.main('reserve',env)
    values=dict(line.split('=',1) for line in output.read_text().splitlines())
    assert values['route']=='primary_present'
    assert S.val(remote,'show-ref')==before


def test_unverified_native_series_does_not_inherit_clean_skip(tmp_path):
    repo,remote,compute,pin,_,primary,_,_,_=fixture(
        tmp_path,source_ready=False,hosted_mapping=True)
    event=J.H.payload('900',ACCOUNTING,pin,primary)
    before=S.val(remote,'show-ref')
    with patch.object(J.I,'ordinary_final_gap_states',return_value={'IWM':'unverified'}):
        with pytest.raises(S.Hold):
            J.Jobs(compute,repo,event,pin,'501',clock=lambda:NOW,verify_run=lambda *_:True)
    assert S.val(remote,'show-ref')==before
