"""classify_run.py V3 fault-timing basis: wall clock (legacy logs) vs monotonic (new chaos.sh logs).

On this WSL2 testbed CLOCK_REALTIME steps forward relative to CLOCK_MONOTONIC, so the wall
`epoch=` stamps in chaos_events.log can drift from the planned fault window by the accumulated
step while the fault itself ran exactly on schedule. New-format logs carry `mono_rel_t0_s`
(seconds after the monotonic T0); when present, the V3 timing check uses it, with the SAME
tolerance as before. Legacy logs keep the old wall-clock check unchanged.

Run:  python3 -m unittest tests.test_classify_fault_timing -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLASSIFY = ROOT / "scripts" / "classify_run.py"
T0 = 1_792_000_000.0
FS, FE = 100, 150


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def build_run(root, applied_wall_off, removed_wall_off, mono_apply=None, mono_remove=None):
    """Minimal otherwise-valid run directory. *_wall_off are seconds after T0 on the wall clock;
    mono_* (optional) are the monotonic offsets written by the new chaos.sh."""
    write(root / "manifest.json", json.dumps({
        "validator_count": 7, "mode": "fixed", "fault_percentage": 20, "fault_start_s": FS,
        "fault_end_s": FE, "schedule_t0_epoch": T0, "run_class": "smoke", "verifier_exit_code": 0}))
    write(root / "verification/verify_tier1.json", json.dumps({"result": "PASS"}))
    write(root / "status.json", json.dumps({"stage": "complete", "validators_ready": 7}))
    rows = ["height,controller_mode,interval_s,verification_status,num_duplicate_txs,num_unique_txs"]
    rows += [f"{h},fixed,1.0,verified,0,100" for h in range(1, 6)]
    write(root / "analysis/per_height.csv", "\n".join(rows) + "\n")
    write(root / "raw/traffic_manifest.json", json.dumps({
        "phases": [[0, 5, 20]],
        "stats": {"skipped_max_in_flight": 0, "http_other": 0, "errors": 0, "attempted": 100,
                  "http_200": 100, "missed_schedule_slots": 0, "scheduled_slots": 100}}))
    a, r = T0 + applied_wall_off, T0 + removed_wall_off
    mono_a = f" mono=1.0 mono_rel_t0_s={mono_apply}" if mono_apply is not None else ""
    mono_r = f" mono=2.0 mono_rel_t0_s={mono_remove}" if mono_remove is not None else ""
    log = [
        f"2026-10-18T00:00:00.000Z epoch={T0 - 20:.3f} target=native SCHEDULE start_epoch={T0:.0f} fault_start_s={FS} fault_end_s={FE} loss_pct=20 validators=[5 6]",
        f"2026-10-18T00:00:00.000Z epoch={a:.3f} target=native FAULT_APPLIED packet_loss_pct=20 validator=5 tcp_ports=26761 chains=INPUT,OUTPUT",
        f"2026-10-18T00:00:00.000Z epoch={a + .1:.3f} target=native FAULT_APPLIED packet_loss_pct=20 validator=6 tcp_ports=26762 chains=INPUT,OUTPUT",
        f"2026-10-18T00:00:00.000Z epoch={a + .2:.3f} target=native TIMING apply_done now_epoch={a + .2:.6f}{mono_a}",
        f"2026-10-18T00:00:00.000Z epoch={r:.3f} target=native FAULT_REMOVED validator=5 tcp_port=26761 rules_removed=2 dropped_pkts_while_active=900",
        f"2026-10-18T00:00:00.000Z epoch={r + .2:.3f} target=native FAULT_REMOVED validator=6 tcp_port=26762 rules_removed=2 dropped_pkts_while_active=700",
        f"2026-10-18T00:00:00.000Z epoch={r + .3:.3f} target=native TIMING remove_done now_epoch={r + .3:.6f}{mono_r}",
    ]
    write(root / "logs/chaos_events.log", "\n".join(log) + "\n")
    write(root / "logs/chaos_final_status.txt",
          "validator-5: NO chaos rules active (clean)\nvalidator-6: NO chaos rules active (clean)\n")


def classify(run_dir):
    p = subprocess.run([sys.executable, str(CLASSIFY), str(run_dir)], capture_output=True, text=True)
    return json.loads(p.stdout), p.returncode


class FaultTimingBasisTests(unittest.TestCase):
    def run_case(self, **kw):
        with tempfile.TemporaryDirectory() as d:
            build_run(Path(d), **kw)
            return classify(d)

    def test_legacy_log_on_schedule_is_valid(self):
        out, rc = self.run_case(applied_wall_off=100.3, removed_wall_off=150.6)
        self.assertEqual(out["invalid_reasons"], [], out)
        self.assertEqual(rc, 0)
        self.assertNotIn("timing_basis", out["fault_actual"])

    def test_legacy_log_with_wall_drift_is_still_flagged(self):
        # Unchanged legacy behaviour: wall offsets 7 s late -> V3 timing reason.
        out, rc = self.run_case(applied_wall_off=107.3, removed_wall_off=157.6)
        self.assertEqual(rc, 1)
        self.assertTrue(any(r.startswith("V3 fault timing off schedule: applied at") for r in out["invalid_reasons"]), out)

    def test_new_log_uses_monotonic_offsets_when_wall_drifted(self):
        # Wall stamps drifted +7 s (clock steps) but the fault ran on the monotonic schedule.
        out, rc = self.run_case(applied_wall_off=107.3, removed_wall_off=157.6, mono_apply=100.3, mono_remove=150.6)
        self.assertEqual(out["invalid_reasons"], [], out)
        self.assertEqual(rc, 0)
        self.assertEqual(out["fault_actual"]["timing_basis"], "monotonic")
        self.assertAlmostEqual(out["fault_actual"]["offset_start_mono_s"], 100.3)
        self.assertAlmostEqual(out["fault_actual"]["offset_end_mono_s"], 150.6)

    def test_new_log_off_schedule_in_monotonic_time_is_invalid(self):
        # Wall stamps look fine, but the monotonic record shows the window was really 6 s late.
        out, rc = self.run_case(applied_wall_off=100.3, removed_wall_off=150.6, mono_apply=106.0, mono_remove=156.0)
        self.assertEqual(rc, 1)
        self.assertTrue(any("V3 fault timing off schedule (monotonic clock)" in r for r in out["invalid_reasons"]), out)

    def test_other_v3_checks_unaffected(self):
        with tempfile.TemporaryDirectory() as d:
            build_run(Path(d), applied_wall_off=100.3, removed_wall_off=150.6, mono_apply=100.3, mono_remove=150.6)
            (Path(d) / "logs/chaos_final_status.txt").write_text("validator-5: ACTIVE packet-loss rules on tcp port 26761\n")
            out, rc = classify(d)
        self.assertEqual(rc, 1)
        self.assertIn("V3 final chaos state not clean", out["invalid_reasons"])


if __name__ == "__main__":
    unittest.main()
