from pathlib import Path
import hashlib,json,subprocess,tempfile,unittest
from scripts.retained_eod_locator import retained_packet


class RetainedLocator(unittest.TestCase):
    def test_exact_original_commit_reads_prior_packet_without_mutating_or_recovering(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            def git(*args):return subprocess.check_output(
                ['git','-C',str(root),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid',*args],
                stderr=subprocess.PIPE).decode().strip()
            def put(rel,obj):
                p=root/'data/market-data'/rel;p.parent.mkdir(parents=True,exist_ok=True)
                p.write_text(json.dumps(obj,sort_keys=True)+'\n');return p.read_bytes()
            git('init','-qb','main');git('commit','-qm','base','--allow-empty')
            day='2026-11-30';session='2026-11-27';sym='SPY'
            run='fixture-1';token=hashlib.sha256(run.encode()).hexdigest()[:16]
            date_prefix=f'collector-state/{day[:7]}/{day}-previous_session_eod-{token}'
            manifest=date_prefix+'-publication.json';diag=date_prefix+'-conflicts.json'
            row=dict(trade_date=session,open='10',high='11',low='9',close='10.5')
            normal=dict(schema_version=1, kind='normalized_daily_price_only_evidence',
                        symbol=sym,execution_day=day,records=[row])
            raw=(json.dumps(normal,sort_keys=True)+'\n').encode()
            packet=f'collector-state/{day[:7]}/price-only-'+hashlib.sha256(raw).hexdigest()+'.json'
            put(packet,normal);put(diag,dict(schema_version=1,trade_date=day,
                diagnostic_authority='non_authoritative_conflict_evidence',
                invocation=dict(mode='previous_session_eod',invocation_id=run),
                retained_price_packet_candidates={sym:packet}))
            def outputs():
                return [dict(path=x,blob_sha=git('hash-object','data/market-data/'+x)) for x in (diag,packet)]
            m=dict(schema_version=1,request_id=run,trade_date=day,stage='previous_session_eod',required_outputs=outputs())
            put(manifest,m);git('add','data');git('commit','-qm','exact ordinary postimage');first=git('rev-parse','HEAD')
            args=dict(repo=root,commit=first,manifest=manifest,diagnostic=diag,
                      execution_day=day,symbol=sym,session=session)
            self.assertIsNone(retained_packet(**args),'an unretained commit cannot be used')
            git('tag','market-data-read/'+first,first)
            self.assertEqual(retained_packet(**args),row)
            self.assertIsNone(retained_packet(**(args|{'session':'2026-11-26'})))
            self.assertIsNone(retained_packet(**(args|{'symbol':'QQQ'})))
            put(manifest,m|{'required_outputs':m['required_outputs'][:1]})
            git('add','data');git('commit','-qm','later alias');second=git('rev-parse','HEAD')
            git('tag','market-data-read/'+second,second)
            self.assertIsNone(retained_packet(**(args|{'commit':second})))
            self.assertEqual(retained_packet(**args),row)
            self.assertEqual(git('status','--porcelain'),'')
            self.assertEqual(git('rev-parse','HEAD'),second)
