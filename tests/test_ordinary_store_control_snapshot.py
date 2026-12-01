"""Allow only identical market snapshots across trusted code-only Store commits."""
from scripts import retained_price_only_slots as S
from scripts.ordinary_store_snapshot import resolve_snapshot
from test_ordinary_eod_schedule_admission import scenario, DAY
from test_ordinary_eod_occurrence import repos

def test_published_parent_survives_the_workflow_only_merge(repos,tmp_path):
    _,store,_=repos
    old=scenario(tmp_path,repos)['base']
    workflow=store/'.github/workflows/ordinary-retained-close.yml'
    workflow.parent.mkdir(parents=True)
    workflow.write_text('name: fixture\n')
    S.val(store,'add','.')
    S.val(store,'commit','-qm','source-only workflow merge')
    head=S.val(store,'rev-parse','HEAD')
    S.val(store,'push','-q','origin','main')
    actual=resolve_snapshot(store,head)
    assert actual is not None
    assert actual.store_base==head
    assert actual.data_commit==old
    assert resolve_snapshot(store,old) is None

def test_unpublished_data_change_is_not_read_from_an_older_tag(repos,tmp_path):
    _,store,_=repos
    old=scenario(tmp_path,repos)['base']
    file=store/S.ROOT/'unpublished.json'
    file.write_text('{}\n')
    S.val(store,'add','.')
    S.val(store,'commit','-qm','unpublished data')
    changed=S.val(store,'rev-parse','HEAD')
    S.val(store,'push','-q','origin','main')
    assert resolve_snapshot(store,changed) is None
    assert resolve_snapshot(store,old) is None

def test_normal_admission_can_start_from_proven_data_parent(repos,tmp_path):
    from scripts.ordinary_eod_schedule_admission import admit
    _, store, _ = repos
    options=scenario(tmp_path,repos)
    old=options['base']
    S.val(store,'commit','--allow-empty','-qm','source-only Store update')
    head=S.val(store,'rev-parse','HEAD')
    S.val(store,'push','-q','origin','main')
    assert old!=head
    options['base']=head
    assert admit(**options)=='reserved'

def test_unknown_control_edits_do_not_reuse_older_data_authority(repos,tmp_path):
    _,store,_=repos
    scenario(tmp_path,repos)
    (store/'other-authority.json').write_text('{}\n')
    S.val(store,'add','.')
    S.val(store,'commit','-qm','unknown control change')
    head=S.val(store,'rev-parse','HEAD')
    S.val(store,'push','-q','origin','main')
    assert resolve_snapshot(store,head) is None

def test_already_complete_is_an_explicit_noop_for_both_routes(repos,tmp_path):
    from datetime import datetime
    from scripts.ordinary_eod_schedule_admission import admit
    from scripts.ordinary_eod_pre_catchup import admit as fallback
    from test_ordinary_eod_occurrence import refs
    origin,store,_=repos
    opts=scenario(tmp_path,repos,gap=False)
    before=refs(origin)
    assert admit(**opts)=='already_qualified'
    assert fallback(store=store,base=opts['base'],
        marker={'accounting_day':DAY,'target_session':'2026-11-27','run_id':'904',
                'origin':{'control_sha':'d'*40}},run_id='904',
        clock=lambda:datetime.fromisoformat(DAY+'T12:35:00+00:00'),
        universe=opts['universe'],config=opts['config'],verify_origin=lambda:True)=='already_qualified'
    assert refs(origin)==before

def test_no_gap_skips_provider_and_publication_only_for_explicit_admission_outcome():
    import yaml
    from pathlib import Path
    wf=Path(__file__).resolve().parents[1]/'.github/workflows/market-data-collector-runtime.yml'
    steps=yaml.safe_load(wf.read_bytes())['jobs']['collect']['steps']
    names={step['name']:step for step in steps}
    for name in ('Collect qualified facts into private Store checkout','Rebuild private Store inventory',
                 'Build Store publication manifest','Persist private Store only','Verify durable Store publication'):
        condition=names[name]['if']
        assert "steps.ordinary_schedule_admission.outputs.already_qualified != 'true'" in condition
        assert "steps.ordinary_pre_admission.outputs.already_qualified != 'true'" in condition
    for name in ('Claim the current ordinary EOD occurrence before requests',
                 'Claim the PRE sibling ordinary EOD occurrence before requests'):
        assert "printf 'already_qualified=true" in names[name]['run']
        assert not any('TWELVE' in k or 'EODHD' in k for k in names[name]['env'])

def test_missing_and_unknown_states_do_not_look_already_complete():
    from scripts.ordinary_store_snapshot import classify_gap_states
    assert classify_gap_states({})=='held'
    assert classify_gap_states({'A':'unverified','B':'native_already_qualified'})=='held'
    assert classify_gap_states({'A':'unverified','B':'verified_exact_target_gap'})=='needs_data'
