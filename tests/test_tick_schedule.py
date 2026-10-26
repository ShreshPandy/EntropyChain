"""traffic_generator.py --tick-ms (opt-in tick schedule). Local mock RPC server only; no testnet.

Checks: default per-slot schedule unchanged; ticks release tps*tick slots together; strict accounting
(attempted + missed == scheduled); expired ticks at phase entry are counted as missed slots (never replayed);
skips are still counted; impossible tick sizes are refused before any traffic is sent.

Run:  python3 -m unittest tests.test_tick_schedule -v
"""
import csv
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEN = ROOT / "scripts" / "traffic_generator.py"

MOCK = """
import asyncio, os, sys
from aiohttp import web
DELAY = float(os.environ.get("MOCK_DELAY_S", "0"))
async def h(r):
    if DELAY: await asyncio.sleep(DELAY)
    return web.json_response({"jsonrpc": "2.0", "id": -1, "result": {"code": 0}})
app = web.Application(); app.router.add_get("/broadcast_tx_async", h)
web.run_app(app, host="127.0.0.1", port=int(sys.argv[1]), print=None)
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(importlib.util.find_spec("aiohttp"), "needs aiohttp")
class TickScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "mock.py").write_text(MOCK)
        self.servers = []

    def tearDown(self):
        for s in self.servers:
            s.terminate()
            s.wait(timeout=5)
        self.tmp.cleanup()

    def start_server(self, delay=0.0):
        port = free_port()
        env = dict(os.environ, MOCK_DELAY_S=str(delay))
        self.servers.append(subprocess.Popen([sys.executable, str(self.dir / "mock.py"), str(port)], env=env,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        return port

    def run_gen(self, port, phases, tick_ms=None, lead=2.0, extra=()):
        cmd = [sys.executable, str(GEN), "--rpc-hosts", f"127.0.0.1:{port}", "--start-epoch", f"{time.time() + lead:.6f}",
               "--phases", phases, "--log-csv", str(self.dir / "s.csv"), "--manifest-out", str(self.dir / "m.json"), *extra]
        if tick_ms is not None:
            cmd += ["--tick-ms", str(tick_ms)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        man = json.load(open(self.dir / "m.json")) if (self.dir / "m.json").exists() else None
        return p, man

    def test_default_is_the_per_slot_schedule(self):
        port = self.start_server()
        p, man = self.run_gen(port, "0:1:20")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((man["schedule_mode"], man["tick_ms"]), ("slot", 0.0))
        self.assertEqual((man["stats"]["scheduled_slots"], man["stats"]["attempted"], man["stats"]["missed_schedule_slots"]), (20, 20, 0))

    def test_ticks_release_tps_times_tick_slots_together_with_strict_accounting(self):
        # A zero-miss run is expected, but a real host stall longer than the 50 ms tick window is allowed to
        # produce misses (the generator must then account for them strictly). So: the accounting invariants must
        # hold on EVERY attempt, and at least one of up to 3 attempts must be miss-free with the exact structure.
        port = self.start_server()
        last = None
        for _attempt in range(3):
            p, man = self.run_gen(port, "0:2:100,2:4:500", tick_ms=50)
            self.assertEqual(p.returncode, 0, p.stderr)
            st = man["stats"]
            rows = list(csv.DictReader(open(self.dir / "s.csv")))
            per_tick = Counter((r["phase_index"], r["t_due_epoch"]) for r in rows)
            # --- invariants on every attempt ---
            self.assertEqual(man["schedule_mode"], "tick")
            self.assertEqual(st["scheduled_slots"], 200 + 1000)
            self.assertEqual(st["attempted"] + st["missed_schedule_slots"], st["scheduled_slots"])
            self.assertEqual(len(rows), st["attempted"])
            nonces = [int(r["nonce"]) for r in rows]
            self.assertEqual(len(nonces), len(set(nonces)))                          # no slot sent twice / replayed
            self.assertTrue(all(v <= (5 if ph == "0" else 25) for (ph, _), v in per_tick.items()))
            self.assertEqual([d["slots_per_tick"] for d in man["phase_entry_diagnostics"]], [5, 25])
            if st["missed_schedule_slots"] != 0:
                last = dict(st)
                continue
            # --- exact structure of a miss-free run ---
            self.assertEqual((st["skipped_max_in_flight"], st["errors"], st["http_other"]), (0, 0, 0), st)
            self.assertEqual(sorted(nonces), list(range(1200)))                      # contiguous nonces
            self.assertEqual({v for (ph, _), v in per_tick.items() if ph == "0"}, {5})   # 100 TPS * 50 ms
            self.assertEqual({v for (ph, _), v in per_tick.items() if ph == "1"}, {25})  # 500 TPS * 50 ms
            self.assertEqual(len(per_tick), 40 + 40)
            return
        self.fail(f"3 attempts in a row had missed slots (host stalls > tick window?): last stats {last}")

    def test_expired_ticks_at_phase_entry_are_missed_not_replayed(self):
        port = self.start_server()
        p, man = self.run_gen(port, "0:2:100", tick_ms=50, lead=-0.12)   # entered 120 ms (2 whole ticks) late
        self.assertEqual(p.returncode, 0, p.stderr)
        st = man["stats"]
        # Interpreter start-up adds to the 120 ms head start, so derive the expected count from the
        # lateness the generator itself reports instead of hard-coding it.
        late = man["phase_entry_diagnostics"][0]["entry_monotonic_lateness_s"]
        expected = 5 * int(late / 0.05 + 1e-9)                            # whole expired ticks * 5 slots/tick
        self.assertGreaterEqual(late, 0.12)
        self.assertGreaterEqual(expected, 10)
        self.assertEqual(st["missed_at_phase_entry"], expected)
        self.assertEqual(st["missed_schedule_slots"], expected)
        self.assertEqual(st["attempted"] + st["missed_schedule_slots"], st["scheduled_slots"])
        rows = list(csv.DictReader(open(self.dir / "s.csv")))
        self.assertEqual(min(int(r["nonce"]) for r in rows), expected)    # expired nonces were consumed, never sent

    def test_concurrency_skips_are_still_counted(self):
        port = self.start_server(delay=0.3)
        p, man = self.run_gen(port, "0:1:100", tick_ms=50, extra=("--max-in-flight", "1"))
        self.assertEqual(p.returncode, 0, p.stderr)
        st = man["stats"]
        self.assertGreater(st["skipped_max_in_flight"], 0)
        self.assertEqual(st["attempted"] + st["missed_schedule_slots"], st["scheduled_slots"])
        rows = list(csv.DictReader(open(self.dir / "s.csv")))
        self.assertEqual(sum(1 for r in rows if r["http_status"] == "-2"), st["skipped_max_in_flight"])

    def test_impossible_tick_is_refused_before_sending(self):
        port = self.start_server()
        p, _ = self.run_gen(port, "0:2:100", tick_ms=30)                  # 3 slots/tick but 66.7 ticks
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("does not divide phase", p.stderr)
        self.assertFalse((self.dir / "s.csv").exists())
        p, _ = self.run_gen(port, "0:2:30", tick_ms=50)                   # 1.5 slots/tick
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
