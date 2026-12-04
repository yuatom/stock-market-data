import json, subprocess, tempfile, unittest
from pathlib import Path
from scripts.build_store_publication_manifest import build_manifest
from test_close_capture_read_bundle import DAY, sha

class ManifestTest(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        repo=Path(t.name)
        subprocess.run(["git","init","-q",str(repo)],check=True)
        self.store=repo/"data/market-data"
        self.snapshot_path=f"snapshots/{DAY[:7]}/{DAY}/close/close-171101-et.json"
        snap=self.store/self.snapshot_path
        snap.parent.mkdir(parents=True)
        capture_path=f"sessions/{DAY[:7]}/{DAY}/regular/1545-1600/twelve_data_basic/close-soxx.json"
        self.capture=self.store/capture_path
        self.capture.parent.mkdir(parents=True)
        raw=b'{"capture":"actual-window-fixture"}\n'
        self.capture.write_bytes(raw)
        snap.write_text(json.dumps({"stage":"close","trade_date":DAY,"target_window":{"start":"15:45","end":"16:00"},
             "data_refs":[{"path":capture_path,"blob_sha":sha(raw),"provider":"twelve_data_basic"}]}),encoding="utf-8")
        self.result=repo/"result.txt"
        self.result.write_text(json.dumps({"snapshot_path":self.snapshot_path,"snapshot_written":True}),encoding="utf-8")
    def build(self,stage="close"):
        path=build_manifest(store_root=self.store,result_file=self.result,request_id="owner",trade_date=DAY,stage=stage)
        return {o["path"]:o["blob_sha"] for o in json.loads(path.read_bytes())["required_outputs"]}
    def test_existing_manifest_seals_companion_and_match(self):
        outputs=self.build()
        self.assertIn(self.snapshot_path,outputs)
        bundles=[p for p in outputs if p.endswith("-capture-read-v1/index.json")]
        self.assertEqual(len(bundles),1)
        locator=json.loads((self.store/bundles[0]).read_bytes())
        for p in locator["parts"]:
            self.assertEqual(outputs[p["path"]],p["blob_sha"])
            self.assertEqual(outputs[p["path"]],sha((self.store/p["path"]).read_bytes()))
    def test_no_other_stage_and_unavailable_is_not_collection_failure(self):
        self.assertFalse(any("-capture-read-v1" in p for p in self.build("open_60m")))
        self.capture.write_bytes(b'{"changed": true}')
        output=self.build()
        self.assertIn(self.snapshot_path,output)
        self.assertFalse(any("-capture-read-v1" in p for p in output))
