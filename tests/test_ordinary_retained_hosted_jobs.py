from scripts import ordinary_retained_hosted_jobs as J


def test_job_artifact_binding_is_not_reusable():
    args=dict(run='123',compute='a'*40,main='b'*40,day='2026-11-30',
              target='2026-11-27',slot='c'*40,budget='d'*40)
    positive=J.job_commitment(**args)
    assert len(positive)==64
    for k,v in [('run','124'),('compute','e'*40),('main','e'*40),('slot','e'*40),
                ('budget','e'*40),('day','2026-12-01'),('target','2026-11-25')]:
        assert positive!=J.job_commitment(**(args|{k:v}))


def test_actual_split_jobs_publish_same_attempt_and_reject_cross_run_tampering(tmp_path):
    import base64
    from unittest.mock import patch
    import pytest
    from test_scheduled_retained_close import fixture,ACCOUNTING,NOW,DAY,OPENSSL,BODY
    from scripts import retained_price_only_source_trust as T

    store,origin,compute,pin,_,main,_,_,scope=fixture(tmp_path,source_ready=False,hosted_mapping=True)
    event=J.H.payload('900',ACCOUNTING,pin,main)
    def jobs(run):
        return J.Jobs(compute,store,event,pin,run,clock=lambda:NOW,verify_run=lambda *_:True)
    ready=jobs('505').reserve()
    args=tuple(ready[k] for k in ('slot','budget','commitment'))
    assert ready['route']=='acquire' and J.S.remote(store,J.S.MAIN)==main
    with pytest.raises(Exception):
        jobs('506').reserve()
    grant=jobs('505').grant
    synthetic_key=bytes.fromhex('302e020100300506032b657004220420'
        '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60')
    signer=J.private_signer(base64.b64encode(synthetic_key),grant['public_key_der'],openssl=OPENSSL)
    def fetch(symbol,day,token):
        assert (symbol,day,token)==('IWM.US',DAY,'synthetic-key')
        assert J.S.val(origin,'rev-parse',jobs('505').slot_ref)==args[0]
        return BODY
    def meter(token):
        assert token=='synthetic-key'
        return dict(apiRequests='19',dailyRateLimit='20',apiRequestsDate=ACCOUNTING,extraLimit='0')
    with pytest.raises(Exception):
        jobs('506').sign(*args,token='synthetic-key',sign=signer,fetch=fetch,usage=meter)
    bundle=jobs('505').sign(*args,token='synthetic-key',sign=signer,fetch=fetch,usage=meter)
    assert J.S.remote(store,J.S.MAIN)==main
    with pytest.raises(Exception):
        jobs('506').publish('acquire',*args,bundle=bundle)
    tampered=J.S.parse(bundle)|{'retained':'e30='}
    with patch.object(T,'OPENSSL',OPENSSL),patch.object(J.W,'current',return_value=NOW):
        with pytest.raises(Exception):
            jobs('505').publish('acquire',*args,bundle=J.S.encode(tampered))
        assert J.S.remote(store,jobs('505').ref) is None
        assert jobs('505').publish('acquire',*args,bundle=bundle)=='published'
    after=J.S.remote(store,J.S.MAIN)
    assert J.S.val(origin,'rev-parse','main^')==main and J.S.remote(store,J.S.TAG+after)==after
    raw=J.S.read(origin,after,J.S.ROOT+J.S.record_path(scope,scheduled=True))
    assert J.S.parse(raw)['close_decimal']=='15.21'


def test_private_workflow_credential_and_artifact_separation():
    import os
    import yaml
    from pathlib import Path
    value=os.environ.get('TEST_PRIVATE_ORDINARY_YAML')
    if value is None:
        import pytest
        pytest.skip('paired private workflow absent from public checkout')
    path=Path(value)
    doc=yaml.safe_load(path.read_text())
    assert doc[True]=={'repository_dispatch':{'types':['ordinary-eod-durable-v1']}}
    jobs=doc['jobs']
    assert jobs['issuer']['permissions']['contents']=='read'
    assert jobs['issuer']['environment']=='ordinary-eodhd-issuer'
    for name in ('reserve','publisher'):
        assert jobs[name]['permissions']['contents']=='write'
        assert 'secrets.' not in str(jobs[name])
        assert "ORDINARY_RETAINED_ACQUISITION_ENABLED == 'true'" in jobs[name]['if']
    assert jobs['publisher']['needs']==['reserve','issuer']
    artifact=jobs['issuer']['steps'][-1]['with']
    assert artifact['overwrite'] is False and artifact['retention-days']==1 and 'github.run_attempt' in artifact['name']
