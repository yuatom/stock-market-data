import json
import tempfile
from datetime import datetime
import unittest
from pathlib import Path
from unittest.mock import patch

import market_data_collection as runtime

DAY='2026-11-27'
ROOT=Path(__file__).resolve().parents[1]
META=dict(symbol='TME',currency='USD',exchange='NYSE',mic_code='XNYS',
          type='American Depositary Receipt',interval='1min',exchange_timezone='America/New_York')
BAR=dict(datetime=DAY+' 12:59:00',open='12',high='12',low='12',close='12',volume='0')


class TwelveCloseListingLineage(unittest.TestCase):
    def capture(self, root, *, metadata=META, symbol='TME', mode='close', nasdaq=False, observed=DAY, duplicate=False, redirect=False, roundtrip=False):
        config=runtime.base.load_yaml(ROOT/'config/market-data-store.yaml')
        access=runtime.base.load_yaml(ROOT/'config/market-data-collector-access.yaml')
        payload=dict(status='ok',values=[BAR],meta=metadata)
        primary=[dict(symbol=symbol,session='regular',event_time=DAY+'T12:59:00-05:00',
                      source_timestamp=DAY+'T12:59:00-05:00',last_sale=12.0)] if nasdaq else []
        transport_body=json.dumps(payload).encode()
        if duplicate:
            transport_body=transport_body.replace(b'"mic_code": "XNYS"',
                                                  b'"mic_code": "XNAS", "mic_code": "XNYS"')
        class Response:
            status=200
            headers={'content-type':'application/json'}
            def __enter__(self):
                return self
            def __exit__(self,*_):
                return None
            def geturl(self):
                return ("https://untrusted.invalid/time_series" if redirect else self.url)
            def read(self):
                return transport_body
        def mock_transport(request, timeout):
            resp=Response()
            resp.url=request.full_url
            return resp
        class Opener:
            def __init__(self, handler):
                self.handler=handler
            def open(self,request,timeout):
                if roundtrip:
                    self.handler.redirect_request(request,None,302,"fixture redirect",{},request.full_url)
                return mock_transport(request,timeout)
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                stamp=datetime.fromisoformat(observed+'T13:03:00-05:00')
                return stamp.astimezone(tz) if tz else stamp
        with patch.object(runtime,'datetime',Clock), \
             patch.dict(runtime.os.environ,{'TWELVE_DATA_API_KEY':'SYNTHETICFIXTURE'}), \
             patch.object(runtime.base.urllib.request,'urlopen',side_effect=mock_transport) as direct, \
             patch.object(runtime.base.urllib.request,'build_opener',side_effect=Opener) as factory, \
             patch.object(runtime.base,'wait_for_twelve_budget'), \
             patch.object(runtime.base,'consume_twelve_credit') as debit, \
             patch.object(runtime,'fetch_nasdaq_regular',return_value=(primary,{})), \
             patch.object(runtime.collection,'context_by_symbol',return_value={}), \
             patch.object(runtime.collection,'sector_symbols',return_value=[]), \
             patch.object(runtime,'_decorate_context_facts',side_effect=lambda _,facts:facts):
            out=runtime.collect_regular_window(mode=mode,stage='close' if mode=='close' else None,
                    trade_date=DAY,start_et='12:45',end_et='13:00',store_root=root,
                    universe_config={},config=config,access=access,eligible_universe=[(symbol,'stocks')])
        self.assertEqual(direct.call_count+factory.call_count,1)
        self.assertEqual(factory.call_count,int(mode=='close' and observed==DAY and symbol in {'TME','UUP'}))
        self.assertEqual(debit.call_count,1)
        if not out['snapshot_written']:
            return None,out
        snapshot=json.loads((root/out['snapshot_path']).read_bytes())
        ref=snapshot['data_refs'][0]
        return runtime.base._verify_local_blob(root,ref['path'],ref['blob_sha']),out

    def test_selected_real_close_capture_contains_only_reviewed_wire_listing(self):
        with tempfile.TemporaryDirectory() as temp:
            capture,out=self.capture(Path(temp),metadata=META|{'irrelevant':'SYNTHETICFIXTURE'})
            self.assertEqual(capture['source_listing'],{k:META[k] for k in ('currency','mic_code','type','exchange')})
            self.assertNotIn('source_listing',str(out))
            self.assertNotIn('SYNTHETICFIXTURE',str(capture))
            self.assertEqual(capture['qualified_facts'][0]['volume'],0)

    def test_unknown_wrong_duplicate_route_or_primary_is_not_attested(self):
        for env in ({'metadata':None},{'metadata':META|{'mic_code':'XNAS'}},
                    {'metadata':META|{'type':'Common Stock'}},
                    {'metadata':META|{'exchange_timezone':'UTC'}},{'metadata':META|{'currency':'CAD'}},{'symbol':'OTHER','metadata':META|{'symbol':'OTHER'}},
                    {'mode':'open_60m'},{'observed':'2026-11-28'},{'nasdaq':True},
                    {'metadata':META|{'exchange':'SYNTHETICFIXTURE'}}):
            with self.subTest(env=env), tempfile.TemporaryDirectory() as temp:
                capture,_=self.capture(Path(temp),**env)
                self.assertNotIn('source_listing',capture)

    def test_conflicting_symbol_or_interval_is_not_a_price_capture(self):
        for changes in (dict(symbol='OTHER'),dict(interval='5min')):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as temp:
                capture,out=self.capture(Path(temp),metadata=META|changes)
                self.assertIsNone(capture)
                self.assertIn('qualification_rejected',out['reason_classes']['TME'])

    def test_uup_persists_exact_synthetic_display_exchange_not_the_requested_label(self):
        metadata=META|dict(symbol='UUP',mic_code='ARCX',type='ETF',exchange='VENUE-FIXTURE')
        with tempfile.TemporaryDirectory() as temp:
            capture,_=self.capture(Path(temp),symbol='UUP',metadata=metadata)
            self.assertEqual(capture['source_listing']['exchange'],'VENUE-FIXTURE')
            self.assertEqual(capture['source_listing']['mic_code'],'ARCX')


    def test_actual_transport_ambiguous_or_off_endpoint_keeps_price_without_listing(self):
        for condition in (dict(duplicate=True),dict(redirect=True),dict(roundtrip=True)):
            with self.subTest(condition=condition), tempfile.TemporaryDirectory() as temp:
                capture,_=self.capture(Path(temp),**condition)
                self.assertEqual(capture['qualified_facts'][0]['close'],12)
                self.assertNotIn('source_listing',capture)
