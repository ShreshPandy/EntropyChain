"""Shared monotonic T0: traffic_generator.py --start-mono.

The runner takes ONE (epoch, monotonic) T0 pair and gives it to traffic and chaos. If the wall clock
steps after the runner's mapping, a generator that re-maps --start-epoch locally would enter its phases
at the wrong time; with --start-mono it must not.

A wall-clock step is injected into the generator process via sitecustomize (time.time() jumps by +1.5 s).
A local mock RPC server is used; no testnet, no firewall.

Run:  python3 -m unittest tests.test_shared_t0 -v
"""
import argparse
import asyncio
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEN = ROOT / "scripts" / "traffic_generator.py"

SITECUSTOMIZE = """
import os, time
_at = os.environ.get("FAKE_STEP_AT_MONO")
if _at:
    _real, _mono, _thr, _off = time.time, time.monotonic, float(_at), float(os.environ.get("FAKE_STEP_S", "1.5"))
    def _stepped():
        return _real() + (_off if _mono() >= _thr else 0.0)
    time.time = _stepped
"""

MOCK = """
import sys
from aiohttp import web
async def h(r): return web.json_response({"jsonrpc": "2.0", "id": -1, "result": {"code": 0}})
app = web.Application(); app.router.add_get("/broadcast_tx_async", h)
web.run_app(app, host="127.0.0.1", port=int(sys.argv[1]), print=None)
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_generator():
    spec = importlib.util.spec_from_file_location("traffic_generator_under_test", GEN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(importlib.util.find_spec("aiohttp"), "needs aiohttp")
class SharedT0Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "site").mkdir()
        (self.dir / "site" / "sitecustomize.py").write_text(SITECUSTOMIZE)
        (self.dir / "mock.py").write_text(MOCK)
        self.port = free_port()
        self.server = subprocess.Popen([sys.executable, str(self.dir / "mock.py"), str(self.port)],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    def tearDown(self):
        self.server.terminate()
        self.server.wait(timeout=5)
        self.tmp.cleanup()

    def gen(self, shared):
        """Run the generator with the wall clock already stepped +1.5 s. T0 is 3 s away."""
        w0, m0 = time.time(), time.monotonic()
        t0_epoch, t0_mono = w0 + 3.0, m0 + 3.0
        env = dict(os.environ, PYTHONPATH=f"{self.dir / 'site'}:{os.environ.get('PYTHONPATH', '')}",
                   FAKE_STEP_AT_MONO=f"{m0 - 1.0:.6f}", FAKE_STEP_S="1.5")
        cmd = [sys.executable, str(GEN), "--rpc-hosts", f"127.0.0.1:{self.port}", "--start-epoch", f"{t0_epoch:.6f}",
               "--phases", "0:2:20", "--log-csv", str(self.dir / "send.csv"), "--manifest-out", str(self.dir / "m.json")]
        if shared:
            cmd += ["--start-mono", f"{t0_mono:.6f}"]
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        entry = re.search(r"event=after_phase_wait phase=0 .*?monotonic=([\d.]+) .*?monotonic_lateness_s=(-?[\d.]+)", p.stdout)
        self.assertIsNotNone(entry, p.stdout)
        return t0_mono, float(entry.group(1)), float(entry.group(2)), json.load(open(self.dir / "m.json"))

    def test_shared_t0_ignores_wall_step_before_generator_starts(self):
        t0_mono, entry_mono, late, man = self.gen(shared=True)
        self.assertAlmostEqual(entry_mono, t0_mono, delta=0.15)       # phase 0 entered at the shared T0
        self.assertLess(abs(late), 0.15)
        self.assertEqual(man["t0_source"], "runner")
        self.assertAlmostEqual(man["t0_mapping_skew_s"], 1.5, delta=0.15)  # the step is REPORTED, not followed
        st = man["stats"]
        self.assertEqual((st["scheduled_slots"], st["missed_schedule_slots"], st["attempted"]), (40, 0, 40))
        diag = man["phase_entry_diagnostics"]
        self.assertEqual(len(diag), 1)
        self.assertIsNotNone(diag[0]["entry_to_first_check_s"])
        self.assertGreaterEqual(diag[0]["entry_to_first_check_s"], 0.0)

    def test_local_mapping_follows_the_step_which_is_why_shared_t0_exists(self):
        # Documents the old behaviour: re-mapping --start-epoch after a wall step enters phase 0 ~1.5 s early.
        t0_mono, entry_mono, _, man = self.gen(shared=False)
        self.assertAlmostEqual(entry_mono, t0_mono - 1.5, delta=0.2)
        self.assertEqual(man["t0_source"], "local")
        self.assertEqual(man["t0_mapping_skew_s"], 0.0)

    def test_start_mono_requires_start_epoch(self):
        p = subprocess.run([sys.executable, str(GEN), "--rpc-hosts", "127.0.0.1:1", "--start-mono", "1.0"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--start-mono requires --start-epoch", p.stderr)

    def test_run_still_works_with_a_namespace_that_lacks_start_mono(self):
        # Existing tests build argparse.Namespace objects by hand; the new attribute must be optional.
        gen = load_generator()
        ns = argparse.Namespace(rpc_hosts=f"127.0.0.1:{self.port}", start_epoch=time.time() + 1.0,
                                phases=[(0, 1, 10)], max_in_flight=50, log_csv=str(self.dir / "ns.csv"),
                                seed=1, tx_size_bytes=100, timeout_s=5.0, manifest_out=str(self.dir / "ns.json"))
        asyncio.run(gen.run(ns))
        man = json.load(open(self.dir / "ns.json"))
        self.assertEqual(man["t0_source"], "local")
        self.assertEqual(man["stats"]["missed_schedule_slots"], 0)
        self.assertEqual(man["stats"]["attempted"], 10)


if __name__ == "__main__":
    unittest.main()
