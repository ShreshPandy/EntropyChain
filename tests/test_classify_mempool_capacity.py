"""classify_run.py mempool warning must use the capacity RECORDED in the run manifest (mempool_capacity_txs).

Historical manifests have no such key and keep the documented legacy default of 5000. The mempool warning is
informational: it never makes a run invalid. Other validity rules are not touched by these tests.

Run:  python3 -m unittest tests.test_classify_mempool_capacity -v
"""
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLASSIFY = ROOT / "scripts" / "classify_run.py"


def build_run(root, peak, capacity="__absent__"):
    def w(rel, text):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    man = {"validator_count": 7, "mode": "fixed", "fault_percentage": 0, "fault_start_s": None, "fault_end_s": None,
           "schedule_t0_epoch": 1_792_000_000, "run_class": "pilot", "verifier_exit_code": 0}
    if capacity != "__absent__":
        man["mempool_capacity_txs"] = capacity
    w("manifest.json", json.dumps(man))
    w("verification/verify_tier1.json", json.dumps({"result": "PASS"}))
    w("status.json", json.dumps({"stage": "complete", "validators_ready": 7}))
    rows = ["height,controller_mode,interval_s,verification_status,num_duplicate_txs,num_unique_txs"]
    rows += [f"{h},fixed,1.0,verified,0,100" for h in range(1, 6)]
    w("analysis/per_height.csv", "\n".join(rows) + "\n")
    w("raw/traffic_manifest.json", json.dumps({"phases": [[0, 5, 20]], "stats": {
        "skipped_max_in_flight": 0, "http_other": 0, "errors": 0, "attempted": 100, "http_200": 100,
        "missed_schedule_slots": 0, "scheduled_slots": 100}}))
    w("raw/mempool_samples.csv", "t_epoch,host,height,mempool_txs,mempool_bytes,ok\n"
      f"1,http://127.0.0.1:26657,1,10,0,1\n2,http://127.0.0.1:26657,2,{peak},0,1\n")


def classify(**kw):
    with tempfile.TemporaryDirectory() as d:
        build_run(Path(d), **kw)
        p = subprocess.run([sys.executable, str(CLASSIFY), d], capture_output=True, text=True)
        return json.loads(p.stdout), p.returncode


def mempool_warnings(out):
    return [w for w in out["warnings"] if "mempool" in w]


class MempoolCapacityTests(unittest.TestCase):
    def test_legacy_manifest_without_key_uses_5000(self):
        out, rc = classify(peak=2600)
        self.assertEqual(rc, 0, out)
        self.assertEqual(mempool_warnings(out), ["mempool peak 2600 >= 50% of 5000 cap"])

    def test_legacy_default_below_half_cap_is_silent(self):
        out, _ = classify(peak=2499)
        self.assertEqual(mempool_warnings(out), [])

    def test_recorded_10000_capacity_is_reported_correctly(self):
        out, rc = classify(peak=10001, capacity=10000)
        self.assertEqual(rc, 0, out)
        self.assertEqual(mempool_warnings(out), ["mempool peak 10001 >= 50% of 10000 cap"])

    def test_recorded_10000_does_not_warn_at_a_level_that_exceeds_half_of_5000(self):
        out, _ = classify(peak=4000, capacity=10000)       # would warn under the old hard-coded 5000 cap
        self.assertEqual(mempool_warnings(out), [])

    def test_boundary_is_inclusive_at_half_capacity(self):
        out, _ = classify(peak=5000, capacity=10000)
        self.assertEqual(mempool_warnings(out), ["mempool peak 5000 >= 50% of 10000 cap"])

    def test_invalid_recorded_capacity_falls_back_with_an_explicit_warning(self):
        for bad in (0, -5, "abc", None):
            with self.subTest(bad=bad):
                out, rc = classify(peak=3000, capacity=bad)
                self.assertEqual(rc, 0, out)
                self.assertIn("invalid mempool_capacity_txs in manifest; using legacy fallback 5000", out["warnings"])
                self.assertIn("mempool peak 3000 >= 50% of 5000 cap", out["warnings"])

    def test_mempool_warning_never_invalidates_a_run(self):
        out, rc = classify(peak=99999, capacity=10000)
        self.assertTrue(out["valid"], out)
        self.assertEqual(out["invalid_reasons"], [])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
