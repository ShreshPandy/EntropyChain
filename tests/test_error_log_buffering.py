"""Error diagnostics must not do file I/O on the scheduling path.

The generator records non-200 responses and request exceptions in <log_csv stem>_errors.jsonl. That file must be
written only AFTER the last request has finished, with the same record shape as before. Local mock server only.

Run:  python3 -m unittest tests.test_error_log_buffering -v
"""
import argparse
import asyncio
import builtins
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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEN = ROOT / "scripts" / "traffic_generator.py"
MOCK = """
import os, sys
from aiohttp import web
STATUS = int(os.environ.get("MOCK_STATUS", "200"))
async def h(r):
    return web.json_response({"jsonrpc": "2.0", "id": -1, "error": {"code": -32603, "message": "Internal error", "data": "mempool is full"}}, status=STATUS) if STATUS != 200 else web.json_response({"result": {"code": 0}})
app = web.Application(); app.router.add_get("/broadcast_tx_async", h)
web.run_app(app, host="127.0.0.1", port=int(sys.argv[1]), print=None)
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(importlib.util.find_spec("aiohttp"), "needs aiohttp")
class ErrorLogBufferingTests(unittest.TestCase):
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

    def server(self, status):
        port = free_port()
        self.servers.append(subprocess.Popen([sys.executable, str(self.dir / "mock.py"), str(port)],
                                             env=dict(os.environ, MOCK_STATUS=str(status)),
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        return port

    def run_in_process(self, port):
        spec = importlib.util.spec_from_file_location("gen_under_test", GEN)
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        csv_path = self.dir / "s.csv"
        ns = argparse.Namespace(rpc_hosts=f"127.0.0.1:{port}", start_epoch=time.time() + 0.5, phases=[(0, 2, 25)],
                                max_in_flight=100, log_csv=str(csv_path), seed=1, tx_size_bytes=100, timeout_s=2.0,
                                manifest_out=str(self.dir / "m.json"))
        opens, real_open = [], builtins.open

        def spy(file, *a, **k):
            if str(file).endswith("_errors.jsonl"):
                opens.append(time.time())
            return real_open(file, *a, **k)
        builtins.open = spy
        try:
            asyncio.run(gen.run(ns))
        finally:
            builtins.open = real_open
        rows = list(csv.DictReader(real_open(csv_path)))
        return opens, rows, json.load(real_open(self.dir / "m.json"))

    def test_http_500_diagnostics_are_written_once_after_the_last_request(self):
        opens, rows, man = self.run_in_process(self.server(500))
        self.assertEqual(man["stats"]["http_other"], 50)
        self.assertTrue(opens, "error log was never opened")
        last_completion = max(float(r["t_send_epoch"]) + float(r["request_latency_s"]) for r in rows)
        self.assertGreaterEqual(min(opens), last_completion - 0.01,
                                "error log was opened while requests were still in flight (file I/O on the hot path)")
        recs = [json.loads(l) for l in open(self.dir / "s_errors.jsonl")]
        self.assertEqual(len(recs), 50)
        self.assertEqual({r["http_status"] for r in recs}, {500})
        self.assertEqual(set(recs[0]), {"timestamp_epoch", "nonce", "phase_index", "host", "http_status", "response_body"})
        self.assertIn("mempool is full", recs[0]["response_body"])
        self.assertEqual(sorted(r["nonce"] for r in recs), list(range(50)))

    def test_request_exceptions_are_recorded_with_the_same_fields_as_before(self):
        opens, rows, man = self.run_in_process(1)           # nothing listens on port 1 -> connection errors
        self.assertEqual(man["stats"]["errors"], 50)
        recs = [json.loads(l) for l in open(self.dir / "s_errors.jsonl")]
        self.assertEqual(len(recs), 50)
        self.assertEqual({r["http_status"] for r in recs}, {-1})
        self.assertEqual(set(recs[0]), {"timestamp_epoch", "nonce", "phase_index", "host", "http_status", "exception_type", "exception_message"})
        last_completion = max(float(r["t_send_epoch"]) + float(r["request_latency_s"]) for r in rows)
        self.assertGreaterEqual(min(opens), last_completion - 0.01)

    def test_no_errors_means_no_error_file(self):
        opens, rows, man = self.run_in_process(self.server(200))
        self.assertEqual((man["stats"]["http_200"], man["stats"]["http_other"], man["stats"]["errors"]), (50, 0, 0))
        self.assertEqual(opens, [])
        self.assertFalse((self.dir / "s_errors.jsonl").exists())

    def test_slot_accounting_is_unchanged_by_error_logging(self):
        _, _, man = self.run_in_process(self.server(500))
        st = man["stats"]
        self.assertEqual(st["attempted"] + st["missed_schedule_slots"], st["scheduled_slots"])


if __name__ == "__main__":
    unittest.main()
