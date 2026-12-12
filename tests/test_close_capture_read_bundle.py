import hashlib, json, tempfile, unittest
from pathlib import Path
from scripts.close_capture_read_bundle import bundle, BundleError

DAY = "2026-12-03"
def sha(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()
class ProducerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = f"sessions/{DAY[:7]}/{DAY}/regular/1545-1600/twelve_data_basic/close-soxx.json"
        self.capture = self.root / self.path
        self.capture.parent.mkdir(parents=True)
        self.bytes = '{"example":"美股📊"}\n'.encode()
        self.capture.write_bytes(self.bytes)
        self.snapshot = self.root / f"snapshots/{DAY[:7]}/{DAY}/close/close-171101-et.json"
        self.snapshot.parent.mkdir(parents=True)
        self.row = {"path":self.path,"blob_sha":sha(self.bytes),"provider":"twelve_data_basic"}
    def build(self, **delta):
        self.snapshot.write_text(json.dumps(dict({"stage":"close","trade_date":DAY,"target_window":{"start":"15:45","end":"16:00"},"data_refs":[self.row]},**delta)),encoding="utf-8")
        return bundle(self.root,self.snapshot,DAY)
    def test_exact_bytes_and_snapshot_pin(self):
        locator, items = self.build()
        self.assertEqual(locator["snapshot_blob_sha"],sha(self.snapshot.read_bytes()))
        self.assertEqual(locator["snapshot_path"],str(self.snapshot.relative_to(self.root)))
        self.assertEqual(locator["parts"][0]["blob_sha"],sha(next(iter(items.values()))))
        self.assertEqual(json.loads(next(iter(items.values())))[0]["body"].encode(),self.bytes)
    def test_reject_stale_altered_missing_or_nonregular(self):
        with self.assertRaises(BundleError): self.build(trade_date="2026-12-02")
        with self.assertRaises(BundleError): self.build(target_window={"start":"15:44","end":"16:00"})
        with self.assertRaises(BundleError): self.build(data_refs=[self.row,self.row])
        self.capture.write_bytes(self.bytes+b" ")
        with self.assertRaises(BundleError): self.build()
        self.capture.unlink()
        with self.assertRaises(BundleError): self.build()
        elsewhere=self.root/"elsewhere.json"
        elsewhere.write_bytes(self.bytes)
        self.capture.symlink_to(elsewhere)
        with self.assertRaises(BundleError): self.build()
if __name__ == "__main__": unittest.main()
