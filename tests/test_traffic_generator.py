import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import traffic_generator as T

import asyncio
from pathlib import Path
import csv
import json
import tempfile
import time
from types import SimpleNamespace
from aiohttp import web

class Tg(unittest.TestCase):
    def test_url_normalisation(self):
        for h in ("localhost:26657", "http://localhost:26657", "127.0.0.1:26657", "http://127.0.0.1:26657/", " localhost:26657 "):
            u = T.normalize_host(h)
            self.assertTrue(u.startswith("http://") and u.count("http://") == 1 and not u.endswith("/"), u)
        self.assertEqual(T.normalize_host("http://a:1"), "http://a:1")
        self.assertEqual(T.normalize_host("https://a:1"), "https://a:1")
        with self.assertRaises(ValueError): T.normalize_host("http://http://a")
    def test_seeded_payload_deterministic(self):
        a = [T.make_tx_hex(7, n, 250) for n in range(50)]
        self.assertEqual(a, [T.make_tx_hex(7, n, 250) for n in range(50)])
        self.assertNotEqual(a[0], T.make_tx_hex(8, 0, 250))
        self.assertEqual(len(set(a)), 50)
        self.assertEqual(len(bytes.fromhex(a[3])), 250)
    def test_schedule_lag_on_time(self):
        self.assertAlmostEqual(T.schedule_lag_s(100.0, 100.0), 0.0)

    def test_schedule_lag_late(self):
        self.assertAlmostEqual(T.schedule_lag_s(100.0, 100.125), 0.125)

    def test_schedule_lag_early_is_zero(self):
        self.assertAlmostEqual(T.schedule_lag_s(100.125, 100.0), 0.0)

    def test_schedule_lag_summary_statistics(self):
        result = T.summarize_schedule_lag([0.0, 0.1, 0.2, 0.3, 0.4])
        self.assertEqual(result["count"], 5)
        self.assertAlmostEqual(result["mean_s"], 0.2)
        self.assertAlmostEqual(result["median_s"], 0.2)
        self.assertAlmostEqual(result["p95_s"], 0.38)
        self.assertAlmostEqual(result["p99_s"], 0.396)
        self.assertAlmostEqual(result["max_s"], 0.4)

    def test_schedule_lag_summary_empty(self):
        result = T.summarize_schedule_lag([])
        self.assertEqual(result["count"], 0)
        for key in ("mean_s", "median_s", "p95_s", "p99_s", "max_s"):
            self.assertIsNone(result[key])

    def test_schedule_lag_summary_single_value(self):
        result = T.summarize_schedule_lag([0.25])
        self.assertEqual(result["count"], 1)
        self.assertAlmostEqual(result["mean_s"], 0.25)
        self.assertAlmostEqual(result["median_s"], 0.25)
        self.assertAlmostEqual(result["p95_s"], 0.25)
        self.assertAlmostEqual(result["p99_s"], 0.25)
        self.assertAlmostEqual(result["max_s"], 0.25)

    def test_phases(self):
        self.assertEqual(T.parse_phases("0:10:5,10:20:9"), [(0.0, 10.0, 5), (10.0, 20.0, 9)])

    def test_first_unexpired_slot_keeps_original_phase_clock(self):
        # Phase starts at 100; at 100.55 with 10 TPS, slots 0..5
        # are expired and slot 6 is the first slot at/after now.
        self.assertEqual(T.first_unexpired_slot(100.0, 101.0, 10, 100.55), 6)

    def test_first_unexpired_slot_before_phase_start(self):
        self.assertEqual(T.first_unexpired_slot(100.0, 101.0, 10, 99.0), 0)

    def test_first_unexpired_slot_caps_at_phase_end(self):
        # No slot may be scheduled at or beyond the exclusive end.
        self.assertEqual(T.first_unexpired_slot(100.0, 101.0, 10, 105.0), 10)

    def test_expired_slots_are_not_replayed(self):
        start, end, tps, now = 100.0, 101.0, 10, 100.55
        next_slot = T.first_unexpired_slot(start, end, tps, now)
        self.assertEqual(next_slot, 6)
        self.assertGreaterEqual(start + next_slot / tps, now)
        self.assertLess(start + next_slot / tps, end)


class TgAsyncIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_run_local_mock_server_accounting_and_lag(self):
        from aiohttp import web

        active = 0
        peak = 0
        received = 0

        async def handler(request):
            nonlocal active, peak, received
            active += 1
            received += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.025)
                return web.json_response({"result": "accepted"})
            finally:
                active -= 1

        app = web.Application()
        app.router.add_get("/broadcast_tx_async", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]

        try:
            with tempfile.TemporaryDirectory() as tmp:
                csv_path = str(Path(tmp) / "traffic.csv")
                manifest_path = str(Path(tmp) / "manifest.json")
                t0 = time.time() + 0.15
                args = SimpleNamespace(
                    rpc_hosts=f"http://127.0.0.1:{port}",
                    phases=[(0.0, 1.0, 5)],
                    start_epoch=t0,
                    max_in_flight=10,
                    log_csv=csv_path,
                    manifest_out=manifest_path,
                    seed=19,
                    tx_size_bytes=64,
                    timeout_s=2.0,
                )

                await T.run(args)

                with open(csv_path, newline="") as f:
                    rows = list(csv.DictReader(f))
                with open(manifest_path, encoding="utf-8") as f:
                    manifest = json.load(f)

                stats = manifest["stats"]
                self.assertLessEqual(peak, args.max_in_flight)
                self.assertLessEqual(manifest["peak_in_flight"], args.max_in_flight)
                self.assertEqual(stats["attempted"], len(rows))
                self.assertEqual(
                    stats["attempted"],
                    stats["http_200"] + stats["http_other"]
                    + stats["errors"] + stats["skipped_max_in_flight"],
                )
                self.assertEqual(received, stats["http_200"])
                self.assertEqual(stats["skipped_max_in_flight"], 0)
                self.assertEqual(stats["missed_schedule_slots"], 0)
                self.assertEqual(
                    stats["attempted"] + stats["missed_schedule_slots"],
                    stats["scheduled_slots"],
                )
                self.assertEqual(manifest["schedule_lag"]["count"], len(rows))

                lags = sorted(float(r["schedule_lag_s"]) for r in rows)
                summary = manifest["schedule_lag"]
                self.assertAlmostEqual(summary["mean_s"], sum(lags) / len(lags))
                self.assertAlmostEqual(summary["max_s"], lags[-1])
                self.assertTrue(all(float(r["t_due_epoch"]) > 0 for r in rows))
        finally:
            await runner.cleanup()


    async def test_saturation_respects_concurrency_limit(self):
        from aiohttp import web

        active = 0
        peak = 0
        received = 0

        async def handler(request):
            nonlocal active, peak, received
            active += 1
            received += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.05)
                return web.json_response({"result": "accepted"})
            finally:
                active -= 1

        app = web.Application()
        app.router.add_get("/broadcast_tx_async", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]

        try:
            with tempfile.TemporaryDirectory() as tmp:
                csv_path = str(Path(tmp) / "traffic.csv")
                manifest_path = str(Path(tmp) / "manifest.json")
                args = SimpleNamespace(
                    rpc_hosts=f"http://127.0.0.1:{port}",
                    phases=[(0.0, 0.2, 200)],
                    start_epoch=time.time() + 0.15,
                    max_in_flight=1,
                    log_csv=csv_path,
                    manifest_out=manifest_path,
                    seed=23,
                    tx_size_bytes=64,
                    timeout_s=2.0,
                )

                await T.run(args)

                with open(csv_path, newline="") as f:
                    rows = list(csv.DictReader(f))
                with open(manifest_path, encoding="utf-8") as f:
                    manifest = json.load(f)

                stats = manifest["stats"]
                self.assertGreater(stats["skipped_max_in_flight"], 0)
                self.assertLessEqual(peak, 1)
                self.assertLessEqual(manifest["peak_in_flight"], 1)
                self.assertEqual(received, stats["http_200"])
                self.assertEqual(stats["attempted"], len(rows))
                self.assertEqual(
                    stats["attempted"],
                    stats["http_200"] + stats["http_other"]
                    + stats["errors"] + stats["skipped_max_in_flight"],
                )
                self.assertEqual(
                    sum(int(row["skipped_max_in_flight"]) for row in rows),
                    stats["skipped_max_in_flight"],
                )
        finally:
            await runner.cleanup()

if __name__ == "__main__": unittest.main()
