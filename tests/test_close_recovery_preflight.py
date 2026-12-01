import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from close_recovery_preflight import _coverage_at, assess

NOW = datetime.fromisoformat("2026-12-01T05:12:41-05:00")


class CloseRecoveryPreflightTests(unittest.TestCase):
    def test_known_prior_session_and_existing_data_require_no_retry(self):
        d = assess("2026-11-30", NOW, lambda day: {"full": ["SPY", "SOXX"], "partial": [], "empty": []})
        self.assertEqual((d["trade_date"], d["status"]), ("2026-11-30", "nothing_missing"))
        self.assertFalse(d["dispatch_authorized"])

    def test_partial_is_not_eligible_for_empty_symbol_retry(self):
        d = assess("2026-11-27", NOW, lambda day: {"full": [], "partial": ["SPY"], "empty": ["SOXX"]})
        self.assertEqual(d["status"], "exact_date_empty_symbol_gap")
        self.assertEqual(d["empty_symbols"], ["SOXX"])
        self.assertEqual(d["partial_count"], 1)
        self.assertEqual(d["target_window"], {"start": "12:45", "end": "13:00"})
        self.assertFalse(d["dispatch_authorized"])

    def test_ambiguous_future_closed_or_not_ended_never_reads_store(self):
        for day in (None, "", "2026-12-02", "2026-11-29", "2026-11-26", "2026-12-01"):
            with self.subTest(trade_date=day):
                with self.assertRaises(ValueError):
                    assess(day, NOW, lambda _: self.fail("Store read on invalid session"))

    def test_partial_only_remains_a_separate_supplement(self):
        d = assess("2026-11-30", NOW, lambda _: {"full": ["SPY"], "partial": ["SOXX"], "empty": []})
        self.assertEqual(d["status"], "partial_window_requires_separate_supplement")
        self.assertEqual(d["empty_symbols"], [])

    def test_exact_commit_uses_existing_close_scope_and_leaves_store_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            market = root / "data/market-data"
            market.mkdir(parents=True)
            (market / "readme.txt").write_text("empty fixture")
            def git(*args):
                return subprocess.check_output(["git", "-C", d, *args], text=True).strip()
            git("init", "-q")
            git("add", "data")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
            pin = git("rev-parse", "HEAD")
            result = assess("2026-11-30", NOW, lambda day: _coverage_at(root.resolve(), pin, day))
            self.assertEqual(result["status"], "exact_date_empty_symbol_gap")
            self.assertIn("SOXX", result["empty_symbols"])
            self.assertFalse(result["dispatch_authorized"])
            self.assertEqual(git("status", "--porcelain", "--untracked-files=all"), "")
            with self.assertRaises(ValueError):
                _coverage_at(root.resolve(), "a" * 40, "2026-11-30")
            (market / "unexpected.json").write_text("{}")
            self.assertIn("SOXX", _coverage_at(root.resolve(), pin, "2026-11-30")["empty"])

    def test_hidden_worktree_pointer_cannot_define_a_gap(self):
        from market_data_collection import write_snapshot
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            market = root / "data/market-data"
            market.mkdir(parents=True)
            write_snapshot(market, stage="close", trade_date="2026-11-30",
                           snapshot_id="historical-test", generated_at="2026-11-30T16:00:05-05:00",
                           data_refs=[], coverage={}, missing=["OUTSIDE_UNIVERSE"],
                           target_window={"start":"15:45","end":"16:00"}, actual_data_cutoff=None)
            def git(*args):
                return subprocess.check_output(["git", "-C", name, *args], text=True).strip()
            prefix = "data/market-data/snapshots/2026-11/2026-11-30/close/"
            git("init", "-q")
            git("add", "data")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
            pin = git("rev-parse", "HEAD")
            git("update-index", "--skip-worktree", prefix+"latest.json")
            (root / (prefix+"latest.json")).unlink()
            self.assertEqual(git("status", "--porcelain"), "")
            from market_data_collection import CoverageContractError
            with self.assertRaisesRegex(CoverageContractError, "missing symbols must be eligible"):
                _coverage_at(root, pin, "2026-11-30")
