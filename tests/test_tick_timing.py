"""Per-tick timing diagnostics in the traffic manifest (tick mode only). Local mock RPC server; no testnet.

Run:  python3 -m unittest tests.test_tick_timing -v
"""
import importlib.util
import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEN = ROOT / "scripts" / "traffic_generator.py"
MOCK = """
import sys
from aiohttp import web
async def h(r): return web.json_response({"result": {"code": 0}})
app = web.Application(); app.router.add_get("/broadcast_tx_async", h)
web.run_app(app, host="127.0.0.1", port=int(sys.argv[1]), print=None)
"""


@unittest.skipUnless(importlib.util.find_spec("aiohttp"), "needs aiohttp")
class TickTimingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.srv = subprocess.Popen([sys.executable, "-c", MOCK, str(self.port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    def tearDown(self):
        self.srv.terminate()
        self.srv.wait(timeout=5)
        self.tmp.cleanup()

    def run_gen(self, *extra):
        out = self.dir / "m.json"
        subprocess.run([sys.executable, str(GEN), "--rpc-hosts", f"127.0.0.1:{self.port}", "--start-epoch", f"{time.time() + 2:.6f}",
                        "--phases", "0:2:100,2:4:500", "--log-csv", str(self.dir / "s.csv"), "--manifest-out", str(out), *extra],
                       capture_output=True, text=True, timeout=90, check=True)
        with open(out) as f:
            return json.load(f)

    def test_tick_mode_records_margin_evidence(self):
        man = self.run_gen("--tick-ms", "50")
        tt = man["tick_timing"]
        self.assertEqual(tt["release_lateness_s"]["count"], 80)       # 40 ticks per phase, every tick released
        self.assertEqual(tt["burst_duration_s"]["count"], 80)
        self.assertGreaterEqual(tt["release_lateness_s"]["max_s"], 0.0)
        self.assertLess(tt["release_lateness_s"]["max_s"], 0.05)      # released inside its own 50 ms window
        self.assertLess(tt["burst_duration_s"]["max_s"], 0.05)
        self.assertEqual(man["stats"]["missed_schedule_slots"], 0)

    def test_slot_mode_has_no_tick_timing(self):
        man = self.run_gen()
        self.assertIsNone(man["tick_timing"])
        self.assertEqual(man["schedule_mode"], "slot")


if __name__ == "__main__":
    unittest.main()
