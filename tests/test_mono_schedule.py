"""Regression tests: fault scheduling must not follow wall-clock (CLOCK_REALTIME) steps.

Background: on this WSL2 testbed CLOCK_REALTIME steps forward by roughly 0.1-1.3 s every
~30 s relative to CLOCK_MONOTONIC. The old chaos.sh recomputed its second wait from the
wall clock, so the fault window ended early by however much the wall clock had stepped.

Run:   python3 -m unittest tests.test_mono_schedule -v
Check another chaos.sh (e.g. the pre-fix backup, which is EXPECTED to fail the
end-of-window test):  CHAOS_SH=/path/to/chaos.sh python3 -m unittest tests.test_mono_schedule -v

The integration tests use a fake `sudo`/iptables and a fake wall-clock step injected via
sitecustomize into the python3 processes chaos.sh spawns. They touch no real firewall.
"""
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHAOS = Path(os.environ.get("CHAOS_SH", ROOT / "chaos.sh"))


def load_helper():
    spec = importlib.util.spec_from_file_location("mono_schedule", ROOT / "scripts" / "mono_schedule.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeClocks:
    """Wall = base + monotonic + step. A step moves wall only."""

    def __init__(self, wall0=1_800_000_000.0, mono0=5000.0):
        self.m = mono0
        self.w0 = wall0 - mono0
        self.step = 0.0
        self.sleeps = []

    def mono(self):
        return self.m

    def wall(self):
        return self.w0 + self.m + self.step

    def sleep(self, s):
        self.sleeps.append(s)
        self.m += s


class MonoHelperUnitTests(unittest.TestCase):
    def setUp(self):
        self.h = load_helper()

    def test_mapping_is_unaffected_by_a_later_wall_step(self):
        c = FakeClocks()
        t0_epoch = c.wall() + 10.0
        t0_mono, bracket = self.h.map_epoch_to_mono(t0_epoch, wall=c.wall, mono=c.mono)
        self.assertAlmostEqual(t0_mono, c.mono() + 10.0, places=6)
        self.assertEqual(bracket, 0.0)
        c.step += 1.3  # wall steps AFTER mapping
        self.assertAlmostEqual(t0_mono, 5010.0, places=6)  # deadline did not move

    def test_wait_ignores_wall_clock_steps(self):
        c = FakeClocks()
        deadline = c.mono() + 8.0

        def sleep_with_step(s):  # wall jumps during the sleep
            c.step += 1.5
            c.sleep(s)

        now, late = self.h.wait_until_mono(deadline, mono=c.mono, sleep=sleep_with_step)
        self.assertAlmostEqual(now, deadline, places=6)
        self.assertEqual(late, 0.0)
        self.assertEqual(len(c.sleeps), 1)  # slept the full monotonic interval

    def test_wait_handles_early_wakeups(self):
        c = FakeClocks()
        deadline = c.mono() + 4.0
        now, late = self.h.wait_until_mono(deadline, mono=c.mono, sleep=lambda s: c.sleep(s / 2))
        self.assertGreaterEqual(now, deadline)
        self.assertLess(late, 0.01)

    def test_past_deadline_returns_immediately_with_lateness(self):
        c = FakeClocks()
        now, late = self.h.wait_until_mono(c.mono() - 0.25, mono=c.mono, sleep=c.sleep)
        self.assertEqual(c.sleeps, [])
        self.assertAlmostEqual(late, 0.25, places=6)

    def test_cli_roundtrip(self):
        helper = str(ROOT / "scripts" / "mono_schedule.py")
        w = time.time()
        out = subprocess.run([sys.executable, helper, "map", f"{w + 1.0:.6f}"], capture_output=True, text=True, check=True).stdout.split()
        t0_mono = float(out[0])
        out = subprocess.run([sys.executable, helper, "wait", f"{t0_mono:.6f}", "0.2"], capture_output=True, text=True, check=True).stdout.split()
        self.assertAlmostEqual(float(out[2]), 0.2, delta=0.15)  # rel_to_t0 ~ offset
        bad = subprocess.run([sys.executable, helper, "bogus"], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)

    def test_monotonic_clock_is_shared_across_processes(self):
        # chaos.sh and traffic_generator.py are separate processes; a shared monotonic T0 is only
        # valid if they read the same CLOCK_MONOTONIC.
        mine = time.monotonic()
        other = float(subprocess.run([sys.executable, "-c", "import time;print(time.monotonic())"],
                                     capture_output=True, text=True, check=True).stdout)
        self.assertLess(abs(other - mine), 2.0)


SUDO_SHIM = r'''#!/usr/bin/env python3
import os, sys, time
a = sys.argv[1:]
if a and a[0] == "-n": a = a[1:]
assert a and a[0] == "iptables", a
a = a[1:]
d = os.environ["FAKE_IPT_DIR"]
state = os.path.join(d, "rules.txt"); ev = os.path.join(d, "events.log")
rules = [l.rstrip("\n").split("\t", 1) for l in open(state)] if os.path.exists(state) else []
def log(op, chain=""):
    with open(ev, "a") as f: f.write(f"{time.monotonic():.6f} {op} {chain}\n")
op = a[0]
if op == "-A":
    rules.append([a[1], " ".join(a[2:])]); log("-A", a[1])
elif op == "-D":
    spec = [a[1], " ".join(a[2:])]
    if spec not in rules: sys.exit(1)
    rules.remove(spec); log("-D", a[1])
elif op == "-S":
    for chain, rest in rules:
        if chain == a[1]: print(f"-A {chain} {rest}")
elif op == "-L":
    for chain, rest in rules:
        ports = rest.split("--ports ")[1].split()[0]
        print(f"      5      500 DROP       tcp  --  *      *       0.0.0.0/0            0.0.0.0/0            "
              f"multiport ports {ports} statistic mode random probability 0.2 /* entropychain-chaos */")
with open(state, "w") as f:
    for chain, rest in rules: f.write(chain + "\t" + rest + "\n")
'''

SITECUSTOMIZE = r'''
import os, time
_at = os.environ.get("FAKE_STEP_AT_MONO")
if _at:
    _real, _mono, _thr, _off = time.time, time.monotonic, float(_at), float(os.environ.get("FAKE_STEP_S", "1.5"))
    def _stepped():
        return _real() + (_off if _mono() >= _thr else 0.0)
    time.time = _stepped
'''


@unittest.skipUnless(shutil.which("bash") and CHAOS.exists(), "needs bash and chaos.sh")
class ChaosScheduleWallStepTests(unittest.TestCase):
    FS, FE = 2.0, 5.0
    TOL = 0.6  # apply/remove latency allowance (fake sudo calls + python start); the bug is >= 1.5 s

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="chaos_test_"))
        (self.tmp / "bin").mkdir()
        (self.tmp / "site").mkdir()
        sudo = self.tmp / "bin" / "sudo"
        sudo.write_text(SUDO_SHIM)
        sudo.chmod(sudo.stat().st_mode | stat.S_IEXEC)
        (self.tmp / "site" / "sitecustomize.py").write_text(SITECUSTOMIZE)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, step_at_mono, shared_t0_mono=None, t0=None, m0=None):
        env = dict(os.environ,
                   PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                   PYTHONPATH=f"{self.tmp / 'site'}:{os.environ.get('PYTHONPATH', '')}",
                   CHAOS_TARGET="native", TARGET_VALIDATORS="5 6",
                   CHAOS_LOG=str(self.tmp / "chaos.log"), NT_DIR=str(self.tmp / "nt"),
                   FAKE_IPT_DIR=str(self.tmp), FAKE_STEP_AT_MONO=f"{step_at_mono:.6f}", FAKE_STEP_S="1.5")
        env.pop("CHAOS_T0_MONO", None)
        if shared_t0_mono is not None:
            env["CHAOS_T0_MONO"] = f"{shared_t0_mono:.6f}"
        r = subprocess.run(["bash", str(CHAOS), "schedule", f"{t0:.3f}", str(self.FS), str(self.FE)],
                           env=env, capture_output=True, text=True, timeout=60)
        events = [l.split() for l in (self.tmp / "events.log").read_text().splitlines()]
        applied = min(float(e[0]) for e in events if e[1] == "-A")
        removed = min(float(e[0]) for e in events if e[1] == "-D")
        return r, applied, removed

    def _clocks(self):
        w0, m0 = time.time(), time.monotonic()
        return w0 + 2.0, m0 + 2.0, m0  # T0 epoch, T0 mono, now mono

    def test_fault_window_follows_monotonic_schedule_despite_wall_step(self):
        t0, t0_mono, m0 = self._clocks()
        r, applied, removed = self._run(step_at_mono=m0 + 1.0, t0=t0)  # step after chaos maps T0
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("FAULT_WINDOW_VERIFIED", r.stdout)
        a_err, r_err = applied - (t0_mono + self.FS), removed - (t0_mono + self.FE)
        self.assertTrue(-0.05 <= a_err <= self.TOL, f"fault applied {a_err:+.3f}s from intended start")
        self.assertTrue(-0.05 <= r_err <= self.TOL,
                        f"fault removed {r_err:+.3f}s from intended end (wall step moved the window)")

    def test_shared_monotonic_t0_survives_wall_step_before_chaos_starts(self):
        t0, t0_mono, m0 = self._clocks()
        r, applied, removed = self._run(step_at_mono=m0 - 1.0, shared_t0_mono=t0_mono, t0=t0)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("source=shared", r.stdout)
        self.assertTrue(-0.05 <= applied - (t0_mono + self.FS) <= self.TOL)
        self.assertTrue(-0.05 <= removed - (t0_mono + self.FE) <= self.TOL)


if __name__ == "__main__":
    unittest.main()
