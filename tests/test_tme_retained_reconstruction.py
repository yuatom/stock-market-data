import hashlib, json, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess, sys, tempfile
SCRIPT=Path(__file__).resolve().parents[1] / "scripts" / "collect_market_data.py"
NOW="2026-11-30T12:00:00+00:00"
def fixture():
    cfg={"schema_version":1,"provider":"massive_stocks","symbol":"TME","listing_mic":"XNYS","currency":"USD","session":"regular","trade_date":"2026-11-27","window_start":"2026-11-27T12:45:00-05:00","window_end_exclusive":"2026-11-27T13:00:00-05:00","request_path":"/v2/aggs/ticker/TME/range/1/minute/1795801500000/1795802340000","request_params":{"adjusted":False,"sort":"asc","limit":15},"basis":"raw_unadjusted_full_source_capture","observed_at":"2026-11-30T10:31:22Z","observed_at_role":"upper_bound_of_completed_request_and_verification","authority":"historical_supplement_not_point_in_time_or_canonical","retention":"mutable_delete_on_license_loss","data_format":"massive_mcp_csv_v1"}
    cfg["payload"]="v,vw,o,c,h,l,t,n\n"+"".join(f"100,10,10,10,11,9,{1795801500000+i*60000},5\n" for i in range(15))
    return cfg
class Test(unittest.TestCase):
    def go(self, cfg, mode="historical-reconstruction", limit=NOW, digest=None):
        raw=json.dumps(cfg,separators=(",",":")).encode()
        with tempfile.TemporaryDirectory() as p:
            f=Path(p)/"payload";f.write_bytes(raw)
            return subprocess.run([sys.executable,str(SCRIPT),"--mode","historical_retained_minute_reconstruction","--asset-file",str(f),"--sha256",digest or hashlib.sha256(raw).hexdigest(),"--usage",mode,"--reconstruction-cutoff",limit],capture_output=True,text=True)
    def test_complete_source_is_usable_only_for_named_reconstruction(self):
        p=self.go(fixture());self.assertEqual(p.returncode,0,p.stderr)
        j=json.loads(p.stdout);self.assertEqual((j["symbol"],j["count"],j["canonical"]),( "TME",15,False))
        self.assertNotIn("payload",j)
    def test_original_cutoff_is_refused(self):
        p=self.go(fixture(),"point-in-time","2026-11-27T18:00:00-05:00");self.assertNotEqual(p.returncode,0);self.assertIn("point_in_time_not_allowed",p.stderr)
    def test_modifications_are_refused(self):
        a=fixture();a["symbol"]="UUP";self.assertNotEqual(self.go(a).returncode,0)
        a=fixture();a["payload"]="\n".join(a["payload"].splitlines()[:-1])+"\n";self.assertNotEqual(self.go(a).returncode,0)
        a=fixture();a["payload"]=a["payload"].replace(",11,9,",",NaN,9,",1);self.assertNotEqual(self.go(a).returncode,0)
        a=fixture();a["payload"]=a["payload"].replace("1795801560000","1795801500000");self.assertNotEqual(self.go(a).returncode,0)
        a=fixture();a["request_params"]["adjusted"]=0;self.assertNotEqual(self.go(a).returncode,0)
        self.assertNotEqual(self.go(fixture(),digest="0"*64).returncode,0)
    def test_never_use_before_actual_observation(self):
        p=self.go(fixture(),limit="2026-11-29T12:00:00+00:00");self.assertNotEqual(p.returncode,0);self.assertIn("observed_after_reconstruction_cutoff",p.stderr)
if __name__=="__main__": unittest.main()
