import unittest
from datetime import datetime, timezone
from historical_minute_owner import stable_claim, validate_scope

D = dict(provider='twelve_data_basic', symbol='TME', currency='USD', exchange='NYSE',
         mic_code='XNYS', type='American Depositary Receipt', session='regular', trade_date='2026-11-27',
         start='12:45', end='13:00', interval='1min')


class HistoricalMinuteScope(unittest.TestCase):
    def test_exact_historical_early_close_and_stable_trade_scope(self):
        scoped=validate_scope(D, datetime(2026,11,30,12,tzinfo=timezone.utc))
        self.assertEqual(stable_claim(scoped),stable_claim(D))
        self.assertNotEqual(stable_claim(scoped),stable_claim(dict(D,symbol='BBB')))
        self.assertEqual(stable_claim(scoped),stable_claim(dict(D,exchange='NASDAQ',mic_code='XNAS')))
        for changed in (dict(D,start='15:45',end='16:00'),dict(D,symbol='../X'),
                        dict(D,trade_date='2026-11-26'),dict(D,provider='another')):
            with self.assertRaises(ValueError):
                validate_scope(changed, datetime(2026,11,30,12,tzinfo=timezone.utc))

    def test_same_day_unreviewed_listing_and_symbol_stop_before_budget(self):
        with self.assertRaisesRegex(ValueError,'historical_minute_not_past_accounting_day'):
            validate_scope(D,datetime(2026,11,27,20,tzinfo=timezone.utc))
        for bad in (dict(D,symbol='ABC'), dict(D,mic_code='XNAS'),dict(D,currency='CAD'),
                    dict(D,type='ETF'),dict(D,symbol='UUP')):
            with self.subTest(bad=bad),self.assertRaisesRegex(ValueError,'historical_minute_listing_unreviewed'):
                validate_scope(bad,datetime(2026,11,30,12,tzinfo=timezone.utc))

    def test_documented_american_depositary_receipt_type_only(self):
        from datetime import datetime, timezone
        now=datetime(2026,11,30,12,tzinfo=timezone.utc)
        scope=dict(D,symbol='TME',mic_code='XNYS',exchange='NYSE',
                   type='American Depositary Receipt')
        self.assertEqual(validate_scope(scope,now),scope)
        for ambiguous in ('ADR','Depositary Receipt','American depositary receipt','Any Security'):
            with self.subTest(ambiguous=ambiguous), self.assertRaises(ValueError):
                validate_scope(dict(scope,type=ambiguous),now)


class HistoricalMinuteLocalGit(unittest.TestCase):
    def test_atomic_claim_survives_ambiguous_transport_and_new_approval(self):
        self._run_claim_replay(complete=False)

    def test_partial_response_is_retained_without_replacing_snapshot(self):
        self._run_claim_replay(complete=True)

    def test_full_matching_grid_emits_unselected_capture_candidate(self):
        self._run_claim_replay(complete='full')

    def test_remote_rewind_after_preflight_cannot_debit_or_send_http(self):
        self._run_claim_replay(complete='rewind')

    def test_legacy_incumbent_without_listing_raw_evidence_only(self):
        self._run_claim_replay(complete='no-old-listing')

    def test_conflicting_retained_listing_is_held_before_debit(self):
        self._run_claim_replay(complete='wrong-old-listing')

    def test_same_day_actual_entry_rejects_before_budget_http(self):
        self._run_claim_replay(complete='same-day')

    def test_wrong_listing_is_retained_but_not_selected(self):
        self._run_claim_replay(complete='bad')

    def test_actual_verifier_git_never_inherits_synthetic_key(self):
        self._run_claim_replay(complete='credential-env')

    def test_echo_and_error_bodies_never_become_git_objects(self):
        for body in ('echo-direct','echo-url','echo-json','provider-error','unknown-shape'):
            with self.subTest(body=body):
                self._run_claim_replay(complete=body)

    def _run_claim_replay(self, complete):
        import hashlib, json, os, shutil, socket, tempfile
        from pathlib import Path
        from unittest.mock import patch
        from historical_minute_owner import COMPUTE, WORKFLOW, MODE, RECEIPT, execute
        from dynamic_daily_owner import blob, encode
        from test_dynamic_daily_owner_integration import git, init
        import market_data_collection as runtime
        import market_data_collectors as collectors
        project=Path(__file__).resolve().parents[1]
        now=(datetime(2026,11,27,20,0,10,tzinfo=timezone.utc) if complete=='same-day'
             else datetime(2026,11,30,12,0,10,tzinfo=timezone.utc))
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else now.astimezone(tz)
        with tempfile.TemporaryDirectory() as scratch, patch.object(socket,'socket',side_effect=AssertionError('network forbidden')):
            top=Path(scratch).resolve()
            compute,_=init(top,'compute',{p:(project/p).read_bytes() for p in (
                'config/market-data-collector-access.yaml','config/market-data-store.yaml')})
            store,origin=init(top,'store',{'data/market-data/seed.json':b'{}\n'})
            data=store/'data/market-data'
            sid='sessions/2026-11/2026-11-27/regular/1245-1300/twelve_data_basic/close-aaa.json'
            (data/sid).parent.mkdir(parents=True)
            capture=encode(dict(provider=D['provider'],trade_date=D['trade_date'],
                session='regular',window={'start':D['start'],'end':D['end']},
                feed_scope='twelve_data_basic_us_equities_limited_realtime_coverage',
                actual_data_cutoff='2026-11-27T12:59:00-05:00',qualified_facts=[
                dict(symbol=D['symbol'],session='regular',source_contract='twelve_data_basic_regular_1min_v1',
                    event_time='2026-11-27T12:59:00-05:00',source_timestamp='2026-11-27T12:59:00-05:00',
                    open=4.0,high=4.0,low=4.0,close=4.0,volume=1)]))
            if complete!='no-old-listing':
                capture_doc=json.loads(capture)
                capture_doc['source_listing']={k:D[k] for k in ('currency','mic_code','type','exchange')}
                if complete=='wrong-old-listing':
                    capture_doc['source_listing']['mic_code']='XNAS'
                capture=encode(capture_doc)
            (data/sid).write_bytes(capture)
            runtime.write_snapshot(data,stage='close',trade_date=D['trade_date'],snapshot_id='prior',
                generated_at='2026-11-27T14:00:00-05:00',data_refs=[
                    dict(path=sid,blob_sha=blob(capture),symbol=D['symbol'],provider=D['provider'],
                        window='12:45-13:00')],coverage={},missing=[],
                target_window={'start':D['start'],'end':D['end']})
            git(store,'add','.');git(store,'commit','-qm','prior verified');git(store,'push','-q','origin','main')
            sha=git(compute,'rev-parse','HEAD')
            def publish_approval(nonce, t, scope=D):
                head=git(store,'rev-parse','HEAD')
                git(store,'checkout','-qb','approval-'+nonce)
                ref=store/RECEIPT
                ref.parent.mkdir(exist_ok=True)
                raw=encode(dict(schema_version=1,mode=MODE,scope=scope,compute_sha=sha,
                    store_base=head,valid_until=t.replace(minute=10).isoformat(),
                    nonce=nonce*64,incumbent_path=sid,incumbent_blob=blob(capture)))
                ref.write_bytes(raw)
                git(store,'add',RECEIPT);git(store,'commit','-qm','synthetic authorized exact byte receipt')
                commitment=hashlib.sha256(b'HISTORICAL-CLOSE-MINUTE-REQUEST-V1\0'+raw).hexdigest()
                git(store,'push','-q','origin',
                    'HEAD:refs/heads/reconciliation-receipts/historical-close-minute/'+sha+'/'+commitment)
                git(store,'checkout','-q','main')
                return commitment
            env=dict(GITHUB_SHA=sha,GITHUB_RUN_ID='100',GITHUB_EVENT_NAME='workflow_dispatch',
                GITHUB_REPOSITORY=COMPUTE,GITHUB_REF='refs/heads/main',GITHUB_ACTOR='yuatom',
                GITHUB_TRIGGERING_ACTOR='yuatom',GITHUB_ACTOR_ID='10399225',GITHUB_RUN_ATTEMPT='1',
                GITHUB_WORKFLOW_REF=WORKFLOW,GITHUB_WORKFLOW_SHA=sha,TWELVE_DATA_API_KEY='FIXTURE-ESCAPED+KEY')
            calls=[]
            wire=[]
            def ambiguous(url,**kwargs):
                kwargs['before_request']()
                calls.append('mock HTTP boundary')
                if complete=='echo-direct':
                    return b'{"status":"ok","meta":{"symbol":"FIXTURE-ESCAPED+KEY"},"values":[]}'
                if complete=='echo-url':
                    return b'{"status":"ok","meta":{"symbol":"FIXTURE-ESCAPED%2BKEY"},"values":[]}'
                if complete=='echo-json':
                    return b'{"status":"ok","meta":{"symbol":"FIXTURE-ESCAPED\\u002bKEY"},"values":[]}'
                if complete=='provider-error':
                    return b'{"status":"error","message":"opaque rejected"}'
                if complete=='unknown-shape':
                    return b'{"status":"ok","meta":{"unknown_field":"mystery"},"values":[]}'
                if not complete:
                    raise TimeoutError('synthetic')
                payload=encode(dict(status='ok',meta=dict(symbol=D['symbol'],interval='1min',
                    currency=D['currency'],exchange=D['exchange'],mic_code='XNAS' if complete=='bad' else D['mic_code'],type=D['type'],
                    exchange_timezone='America/New_York'),values=[dict(datetime=f'2026-11-27 12:{minute}:00',
                    open='4.00',high='4.00',low='4.00',close='4.00',volume='1')
                    for minute in (range(45,60) if complete in {'full','no-old-listing'} else (48,))]))
                wire.append(payload)
                return payload
            with patch.object(collectors,'datetime',Clock),patch.object(collectors,'_http_raw',side_effect=ambiguous):
                c=publish_approval('a',now)
                if complete=='same-day':
                    before=git(origin,'rev-parse','main')
                    with self.assertRaisesRegex(ValueError,'historical_minute_not_past_accounting_day'):
                        execute(store,compute,env|dict(HISTORICAL_MINUTE_COMMITMENT=c),clock=lambda:now)
                    self.assertEqual(calls,[])
                    self.assertEqual(git(origin,'rev-parse','main'),before)
                    return
                if complete=='wrong-old-listing':
                    with self.assertRaisesRegex(ValueError,'historical_minute_incumbent_listing_conflict'):
                        execute(store,compute,env|dict(HISTORICAL_MINUTE_COMMITMENT=c),clock=lambda:now)
                    self.assertEqual(calls,[])
                    self.assertFalse((data/'collector-state/2026-11/2026-11-30-twelve-data-budget.json').exists())
                    return

                if complete=='rewind':
                    import admit_market_data_baseline as owner
                    real=owner.git
                    old=git(origin,'rev-parse','main')
                    rewind=git(origin,'rev-parse','main^')
                    def push_rewind(repo,*args):
                        if args[0]=='push' and any('refs/heads/main:' in arg for arg in args[1:]):
                            git(origin,'update-ref','refs/heads/main',rewind,old)
                        return real(repo,*args)
                    with patch.object(owner,'git',side_effect=push_rewind),self.assertRaises(Exception):
                        execute(store,compute,env|dict(HISTORICAL_MINUTE_COMMITMENT=c),clock=lambda:now)
                    self.assertEqual(git(origin,'rev-parse','main'),rewind)
                    self.assertEqual(calls,[])
                    return
                if complete=='credential-env':
                    # Read only a chosen synthetic match in actual Git children.
                    actual_git=shutil.which('git')
                    shim=top/'git'; trace=top/'git-child-trace'
                    shim.write_text('#!/bin/sh\n'
                        'if [ "${TWELVE_DATA_API_KEY:-}" = "FIXTURE_MARKER" ]; then\n'
                        f"  printf 'fixture marker inherited\\n' >> '{trace}'\n"
                        'fi\n'
                        f'exec "{actual_git}" "$@"\n')
                    shim.chmod(0o700)
                    with patch.dict(os.environ,{'TWELVE_DATA_API_KEY':'FIXTURE_MARKER',
                         'PATH':str(top)+os.pathsep+os.environ['PATH']}):
                        actual=execute(store,compute,env|dict(HISTORICAL_MINUTE_COMMITMENT=c),
                                       clock=lambda:now)
                    self.assertEqual(actual['new_minutes'],1)
                    self.assertFalse(trace.exists(),'a local Git child inherited the synthetic provider marker')
                    return
                if not complete:
                    with self.assertRaises(TimeoutError):
                        execute(store,compute,env|dict(HISTORICAL_MINUTE_COMMITMENT=c),clock=lambda:now)
                else:
                    actual=execute(store,compute,env|dict(HISTORICAL_MINUTE_COMMITMENT=c),clock=lambda:now)
                    if complete in {'echo-direct','echo-url','echo-json','provider-error','unknown-shape'}:
                        self.assertEqual(actual,dict(status='unretained_response_stop_no_retry',
                                                     production_capture_changed=False))
                        self.assertFalse(list((data/'collector-state/historical-close-minute').glob('*.raw')))
                        terminals=list((data/'collector-state/historical-close-minute').glob('*-terminal.json'))
                        self.assertEqual(len(terminals),1)
                        outcome=json.loads(terminals[0].read_text())
                        self.assertFalse(outcome['automatic_retry_allowed'])
                        self.assertEqual(outcome['status'],actual['status'])
                        if complete=='echo-direct':
                            c2=publish_approval('b',now)
                            with self.assertRaisesRegex(ValueError,'historical_minute_already_claimed'):
                                execute(store,compute,env|dict(GITHUB_RUN_ID='101',HISTORICAL_MINUTE_COMMITMENT=c2),
                                        clock=lambda:now)
                            self.assertEqual(len(calls),1)
                        remote_head=git(origin,'rev-parse','main')
                        self.assertEqual(len(git(origin,'rev-list','--parents','-n','1',remote_head).split()),2)
                        self.assertNotIn('FIXTURE-ESCAPED',git(origin,'log','-p','main','--','data/market-data'))
                        self.assertEqual(json.loads((data/'collector-state/2026-11/2026-11-30-twelve-data-budget.json').read_text())['credits'],1)
                        return
                    candidates=list((data/'collector-state/historical-close-minute').glob('*-candidate.json'))
                    if complete=='bad':
                        self.assertEqual(actual,dict(status='rejected_response_retained_no_retry',
                                                     production_capture_changed=False))
                        self.assertFalse(candidates)
                    elif complete=='no-old-listing':
                        self.assertEqual(actual,dict(status='incumbent_listing_unproven_raw_only',
                                                     production_capture_changed=False))
                        self.assertFalse(candidates)
                    elif complete=='full':
                        self.assertEqual(actual,dict(new_minutes=14,unknown_minutes=0,single_capture_complete=True,
                                                     production_capture_changed=False))
                        self.assertEqual(len(candidates),1)
                        capture_candidate=json.loads(candidates[0].read_bytes())
                        self.assertEqual(len(capture_candidate['qualified_facts']),15)
                        self.assertFalse(capture_candidate['recovery_provenance']['published_as_close_snapshot'])
                    else:
                        self.assertEqual(actual,dict(new_minutes=1,unknown_minutes=13,single_capture_complete=False,
                                                     production_capture_changed=False))
                        self.assertFalse(candidates)
                    raw_files=list((data/'collector-state/historical-close-minute').glob('*.raw'))
                    self.assertEqual([f.read_bytes() for f in raw_files],wire)
                    self.assertEqual((data/sid).read_bytes(),capture)
                    self.assertEqual(git(store,'diff','HEAD~2','HEAD','--',str(data/'snapshots')),'')
                ledger=data/'collector-state/2026-11/2026-11-30-twelve-data-budget.json'
                self.assertEqual(json.loads(ledger.read_text())['credits'],1)
                self.assertEqual(len(list((data/'collector-state/historical-close-minute').glob('*-claim.json'))),1)
                now=datetime(2026,12,1,12,0,10,tzinfo=timezone.utc)
                c=publish_approval('b',now,dict(D,exchange='OTHER'))
                before=git(origin,'rev-parse','main')
                with self.assertRaisesRegex(ValueError,'historical_minute_already_claimed'):
                    execute(store,compute,env|dict(GITHUB_RUN_ID='101',HISTORICAL_MINUTE_COMMITMENT=c),clock=lambda:now)
                self.assertEqual(git(origin,'rev-parse','main'),before)
                self.assertEqual(len(calls),1)
                self.assertFalse((data/'collector-state/2026-12/2026-12-01-twelve-data-budget.json').exists())


class HistoricalMinuteWiring(unittest.TestCase):
    def test_existing_collector_routes_only_explicit_mode_and_skips_shared_writers(self):
        from pathlib import Path
        import yaml
        root=Path(__file__).resolve().parents[1]/'.github/workflows'
        caller=yaml.safe_load((root/'market-data-collector.yml').read_text())
        runtime=yaml.safe_load((root/'market-data-collector-runtime.yml').read_text())
        self.assertIn('inputs.historical_minute_commitment',caller['jobs']['run']['if'])
        self.assertIn("github.actor_id == '10399225'",caller['jobs']['run']['if'])
        self.assertEqual(caller['jobs']['run']['with']['historical_minute_commitment'],
                         "${{ inputs.historical_minute_commitment || '' }}")
        self.assertEqual(runtime['concurrency']['group'],'market-data-collector')
        steps=runtime['jobs']['collect']['steps']
        owner=next(s for s in steps if s['name']=='Execute exact historical Close-minute maintenance')
        self.assertEqual(owner['if'], "steps.invocation.outputs.mode == 'historical_close_minute_supplement'")
        self.assertIn('quiet_private_store.py run-historical-close-minute --repo .',owner['run'])
        for name in ('Collect qualified facts into private Store checkout','Rebuild private Store inventory',
                     'Build Store publication manifest','Persist private Store only','Verify durable Store publication'):
            self.assertIn("steps.invocation.outputs.mode != 'historical_close_minute_supplement'",
                          next(s['if'] for s in steps if s['name']==name))


    def test_quiet_wrapper_passes_key_only_to_exact_owner_program(self):
        from unittest.mock import patch
        import os
        import subprocess
        import scripts.quiet_private_store as quiet
        with patch.dict(os.environ,{'MARKET_DATA_STORE_TOKEN':'SYNTHETIC_TOKEN','TWELVE_DATA_API_KEY':'SYNTHETIC_KEY'}), \
             patch.object(quiet.subprocess,'run',return_value=subprocess.CompletedProcess([],0,
                 stdout=(quiet.STORE_URL+'\n').encode())),patch.object(quiet,'quiet_call') as invoke, \
             patch('builtins.print'):
            self.assertNotIn('TWELVE_DATA_API_KEY',quiet.git_environment('SYNTHETIC_TOKEN'))
            self.assertEqual(quiet.main(['run-historical-close-minute','--repo','.']),0)
            args=invoke.call_args.args[0];kwargs=invoke.call_args.kwargs
            self.assertTrue(args[2].endswith('/scripts/historical_minute_owner.py'))
            self.assertEqual(kwargs['env']['TWELVE_DATA_API_KEY'],'SYNTHETIC_KEY')
            self.assertNotIn('MARKET_DATA_STORE_TOKEN',kwargs['env'])
            self.assertNotIn('SYNTHETIC_KEY',' '.join(args))


class HistoricalMinuteVerification(unittest.TestCase):
    def test_verifier_cannot_drop_or_alias_pin_manifest_outputs(self):
        import json
        from pathlib import Path
        from unittest.mock import patch
        import historical_minute_owner as h
        writer=object.__new__(h.HistoricalMinutePublisher)
        writer.expected_outputs=[dict(path='collector-state/x.json',blob_sha='a'*40)]
        writer.budget_relative='data/market-data/budget.json'
        writer.request_id='1-1'
        writer.day='2026-11-30'
        sha='b'*40
        receipt=dict(status='durability_verified',writer_status='store_persisted',
            store_commit_sha=sha,remote_main_sha=sha,durability_ref='refs/tags/market-data-read/'+sha,
            verified_required_outputs=[dict(path='data/market-data/collector-state/x.json',blob_sha='a'*40)])
        manifest=dict(stage=h.MODE,request_id=writer.request_id,trade_date=writer.day,
            required_outputs=writer.expected_outputs)
        for changes in (dict(durability_ref='refs/tags/market-data-read/'+'c'*40),
                        dict(remote_main_sha='c'*40), dict(verified_required_outputs=[])):
            with self.subTest(changes=changes), \
                 patch.object(h.budget_owner,'_run',return_value=json.dumps(receipt|changes)), \
                 patch.object(h.budget_owner,'git') as git, self.assertRaises(ValueError):
                writer.verify_payload(Path('.'),sha)
                git.assert_not_called()
        with patch.object(h.budget_owner,'_run',return_value=json.dumps(receipt)), \
             patch.object(h.budget_owner,'git',return_value=json.dumps(manifest|dict(trade_date='2026-11-27'))), \
             self.assertRaises(ValueError):
            writer.verify_payload(Path('.'),sha)
