from datetime import datetime,timezone
from pathlib import Path
from unittest import TestCase
from scripts import retained_price_only_source_policy as P
from scripts import retained_price_only_slots as S

class Eligibility(TestCase):
    def test_spy_requires_reviewed_listing_and_original_eodhd_bytes(self):
        import base64
        profile=self.allowed('eodhd_eod','eodhd','https://eodhd.com')
        expected=dict(mic='ARCX',symbol='SPY',asset_class='etf',currency='USD',session='regular',
            basis=S.AS_TRADED,trade_date='2026-11-27')
        ref={'isin':'US78462F1030',
             'vendor':'https://eodhd.com/financial-summary/SPY.US',
             'issuer':'https://www.ssga.com/us/en/intermediary/etfs/state-street-spdr-sp-500-etf-trust-spy'}
        raw=b'[{"date":"2026-11-27","open":10,"high":12,"low":9,"close":11.22}]'
        observation=expected|dict(schema_version=2,kind=P.LICENSED,provider_identity='eodhd',
            scheduled_close_et='13:00',close_decimal='11.22',provider_symbol='SPY.US',
            body_base64=base64.b64encode(raw).decode(),identity_binding=ref)
        def resolve(o):
            return P.import_prices(profile,S.encode(o),expected=expected,scheduled_close='13:00',record_schema_version=2)
        self.assertEqual(resolve(observation),'11.22')
        for changed in (
                observation|{'identity_binding':dict(ref,isin='US78462F1121')},
                observation|{'provider_symbol':'IVV.US'},observation|{'close_decimal':'11.23'},
                {k:v for k,v in observation.items() if k!='identity_binding'}):
            with self.subTest(changed=changed),self.assertRaises(P.PolicyHold):
                resolve(changed)

    def setUp(self):
        release=S.parse((Path(__file__).resolve().parents[1]/P.POLICY_PATH).read_bytes())
        self.web=release|{'profiles':[p for p in release['profiles'] if p['source_id'] in P.WEB]}
        self.raw=S.encode(self.web)
    def allowed(self,key,provider,origin):
        return dict(source_id=key,provider_identity=provider,role='admission_eligible',
            adapter='licensed_regular_daily_price_export_v1',origin=origin,license_sha256='a'*64,valid_from='2026-01-01T00:00:00Z',valid_until='2026-03-01T00:00:00Z')
    def test_web_is_corroboration_only_even_if_config_attempts_self_promotion(self):
        loaded=P.load_policy(self.raw)
        self.assertEqual({x['role'] for x in loaded.values()},{'corroboration_only'})
        with self.assertRaises(P.PolicyHold):
            P.select(loaded,{x['source_id']:x['origin'] for x in loaded.values()},now=datetime(2026,1,14,tzinfo=timezone.utc))
        self.web['profiles'][0]['role']='admission_eligible'
        with self.assertRaises(P.PolicyHold):P.load_policy(S.encode(self.web))
    def test_only_pinned_distinct_licensed_providers_can_be_selected(self):
        a=self.allowed('synthetic_a','fixture_a','https://a.example.invalid')
        b=self.allowed('synthetic_b','fixture_b','https://b.example.invalid')
        urls={'synthetic_a':'https://a.example.invalid/price','synthetic_b':'https://b.example.invalid/price'}
        def select(x,y,location=urls):
            return P.select(P.load_policy(S.encode(self.web|{'profiles':self.web['profiles']+[x,y]})),location,now=datetime(2026,1,14,tzinfo=timezone.utc))
        self.assertEqual(set(select(a,b)),set(urls))
        for x,y,location in [(a,b|{'provider_identity':'fixture_a'},urls),
                              (a,b|{'license_sha256':None},urls),
                              (a,b|{'valid_until':'2026-01-13T00:00:00Z'},urls),
                              (a,b|{'origin':'https://other.websol.barchart.com'},urls|{'synthetic_b':'https://other.websol.barchart.com/data'}),
                              (a,b,urls|{'synthetic_b':'https://other.example.invalid/price'}),
                              (a,b,{'unknown':urls['synthetic_a'],'synthetic_b':urls['synthetic_b']})]:
            with self.subTest(y=y,location=location),self.assertRaises(P.PolicyHold):select(x,y,location)
    def test_exact_offline_import_requires_identity_date_and_price_basis(self):
        a=self.allowed('synthetic_a','fixture_a','https://a.example.invalid')
        identity=dict(mic='XNMS',symbol='XQX',asset_class='etf',currency='USD',session='regular',
                      basis='split_adjusted_price_only',trade_date='2026-01-12')
        row=identity|dict(schema_version=1,kind='licensed_regular_daily_price_export_v1',
                          provider_identity='fixture_a',scheduled_close_et='16:00',
                          ohlc=dict(open='10.05',high='12.18',low='9.22',close='11.11'))
        self.assertEqual(P.import_prices(a,S.encode(row),expected=identity,scheduled_close='16:00'),row['ohlc'])
        for change in ({'basis':'total_return'},{'symbol':'AAA'},{'trade_date':'2026-01-16'},
                       {'kind':'net_asset_value'},{'session':'after_hours'},
                       {'ohlc':row['ohlc']|{'after_hours_close':'11.12'}},
                       {'provider_identity':'other'},{'volume':0},{'scheduled_close_et':'13:00'}):
            with self.subTest(change=change),self.assertRaises(P.PolicyHold):
                P.import_prices(a,S.encode(row|change),expected=identity,scheduled_close='16:00')

    def test_exact_licensed_close_export_accepts_only_close_v2_with_same_basis(self):
        profile=self.allowed('synthetic_a','fixture_a','https://a.example.invalid')
        identity=dict(mic='XNMS',symbol='SOXX',asset_class='etf',currency='USD',session='regular',
                      basis='split_adjusted_price_only',trade_date='2026-01-12')
        row=identity|dict(schema_version=2,kind=P.LICENSED,provider_identity='fixture_a',
                          scheduled_close_et='16:00',close_decimal='13.42')
        def load(r, version=2):
            return P.import_prices(profile,S.encode(r),expected=identity,scheduled_close='16:00',
                                   record_schema_version=version)
        self.assertEqual(load(row),'13.42')
        for invalid in [row|{'volume':3},row|{'ohlc':{'close':'13.42'}},
                        row|{'basis':'unadjusted'},row|{'close_decimal':'13.420'},
                        row|{'close_decimal':'0.00'},row|{'close_decimal':'13.٤٢'},
                        row|{'close_decimal':'1٣.42'},row|{'schema_version':True}]:
            with self.assertRaises(P.PolicyHold):
                load(invalid)
        with self.assertRaises(P.PolicyHold):
            load(row,1)

    def test_single_source_still_requires_valid_pinned_license_and_safe_url(self):
        row=self.allowed('eodhd_eod','eodhd','https://eodhd.com')
        policy=P.load_policy(S.encode(self.web|{'profiles':self.web['profiles']+[row]}))
        now=datetime(2026,1,14,tzinfo=timezone.utc)
        url='https://eodhd.com'
        self.assertEqual(P.select(policy,{'eodhd_eod':url},now=now),{'eodhd_eod':row})
        for urls in ({'unregistered':url},{'eodhd_eod':url+'?apikey=synthetic'},
                     {'eodhd_eod':url+'/export/token/SYNTHETIC_DO_NOT_PERSIST'},
                     {'eodhd_eod':'https://other.example.invalid/price'},
                     {'stockanalysis_spglobal_historical_html':'https://stockanalysis.com/x'}):
            with self.subTest(urls=urls),self.assertRaises(P.PolicyHold):
                P.select(policy,urls,now=now)

    def test_eodhd_as_traded_export_is_reconciled_to_exact_wire_close(self):
        import base64
        eligible=self.allowed('eodhd_eod','eodhd','https://eodhd.com')
        key=dict(mic='XNMS',symbol='SOXX',asset_class='etf',currency='USD',session='regular',
                 basis='as_traded_price_only',trade_date='2026-01-12')
        wire=b'[{"date":"2026-01-12","close":14.02,"adjusted_close":12.34}]'
        record=key|dict(schema_version=2,kind=P.LICENSED,provider_identity='eodhd',
            scheduled_close_et='16:00',close_decimal='14.02',provider_symbol='SOXX.US',
            body_base64=base64.b64encode(wire).decode('ascii'))
        def checked(row,profile=eligible):
            return P.import_prices(profile,S.encode(row),expected=key,scheduled_close='16:00',record_schema_version=2)
        self.assertEqual(checked(record),'14.02')
        for change in ({'close_decimal':'12.34'},{'provider_symbol':'SPY.US'},{'body_base64':'!'},
                       {'body_base64':base64.b64encode(wire.replace(b'01-12',b'01-09')).decode()}):
            with self.subTest(change=change),self.assertRaises(P.PolicyHold): checked(record|change)
        with self.assertRaises(P.PolicyHold):
            checked(record,eligible|{'origin':'https://example.invalid'})
        with self.assertRaises(P.PolicyHold):
            checked({k:v for k,v in record.items() if k!='body_base64'})
        split=key|{'basis':'split_adjusted_price_only'}
        with self.assertRaises(P.PolicyHold):
            P.import_prices(eligible,S.encode({k:v for k,v in (record|split).items()
                if k not in {'provider_symbol','body_base64'}}),expected=split,
                scheduled_close='16:00',record_schema_version=2)

    def test_eodhd_origin_and_identity_cannot_be_aliased(self):
        exact=self.allowed('eodhd_eod','eodhd','https://eodhd.com')
        for changes in ({'source_id':'other','provider_identity':'alias'},
                        {'origin':'https://other.example.invalid'},
                        {'source_id':'other'},
                        {'provider_identity':'alias'}):
            with self.subTest(changes=changes),self.assertRaises(P.PolicyHold):
                P.load_policy(S.encode(self.web|{'profiles':self.web['profiles']+[exact|changes]}))
        self.assertIn('eodhd_eod',P.load_policy(S.encode(self.web|{'profiles':self.web['profiles']+[exact]})))

    def test_licensed_barchart_api_is_distinct_from_public_corroboration(self):
        api=self.allowed('barchart_ondemand_history','barchart_ondemand','https://ondemand.websol.barchart.com')
        def load(p):
            return P.load_policy(S.encode(self.web|{'profiles':self.web['profiles']+[p]}))
        now=datetime(2026,1,14,tzinfo=timezone.utc)
        self.assertEqual(P.select(load(api),{api['source_id']:api['origin']},now=now),{api['source_id']:api})
        for change in ({'source_id':'other'},{'provider_identity':'generic'},
                       {'origin':'https://raymondjames.websol.barchart.com'},{'license_sha256':None}):
            with self.subTest(change=change),self.assertRaises(P.PolicyHold):
                load(api|change)
