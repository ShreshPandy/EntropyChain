import csv
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from typing import Optional
from pathlib import Path

ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..")
)

SCRIPTS_DIR = os.path.join(ROOT, "scripts")

if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

# Load analyze_and_plot.py directly from the scripts directory.
# This avoids Pylance's unresolved-import warning for this module.
ANALYZE_AND_PLOT_PATH = os.path.join(
    SCRIPTS_DIR,
    "analyze_and_plot.py",
)

SPEC = importlib.util.spec_from_file_location(
    "analyze_and_plot",
    ANALYZE_AND_PLOT_PATH,
)

if SPEC is None or SPEC.loader is None:
    raise ImportError(
        f"Cannot load analyze_and_plot.py from: "
        f"{ANALYZE_AND_PLOT_PATH}"
    )

A = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = A
SPEC.loader.exec_module(A)


def mk_run(
    base,
    mode,
    rid,
    cls="research",
    valid_overrides=None,
    n=40,
    interval=1.2,
    skipped=0,
    http_other=0,
    fault=True,
    verify="PASS",
    dup=0,
    drop=500,
    seed=1,
    sched=None,
    fault_at=10,
    no_schedule=False,
):
    d = os.path.join(base, mode, rid)

    for subdir in ("raw", "logs", "analysis", "verification"):
        os.makedirs(os.path.join(d, subdir), exist_ok=True)

    sched = sched or [[0, 40, 100]]

    manifest = {
        "schema_version": 2,
        "experiment_id": rid,
        "run_class": cls,
        "mode": mode,
        "seed": seed,
        "validator_count": 7,
        "fault_percentage": 20 if fault else 0,
        "fault_start_s": 10.0 if fault else None,
        "fault_end_s": 20.0 if fault else None,
        "workload_schedule": sched,
        "fault_model": "p2p_packet_loss" if fault else "none",
        "tx_size_bytes": 250,
        "max_in_flight": 200,
        "genesis_hash": "g1",
        "schedule_t0_epoch": 1000,
    }

    with open(
        f"{d}/manifest.json", "w", encoding="utf-8"
    ) as f:
        json.dump(manifest, f)

    with open(
        f"{d}/status.json", "w", encoding="utf-8"
    ) as f:
        json.dump(
            {
                "stage": "complete",
                "validators_ready": 7,
            },
            f,
        )

    with open(
        f"{d}/verification/verify_tier1.json",
        "w",
        encoding="utf-8",
    ) as f:
        json.dump(
            {
                "result": verify,
                "failures": (
                    [{"reason": "x"}]
                    if verify != "PASS"
                    else []
                ),
            },
            f,
        )

    total = sum(
        (end - start) * tps
        for start, end, tps in sched
    )

    with open(
        f"{d}/raw/traffic_manifest.json",
        "w",
        encoding="utf-8",
    ) as f:
        json.dump(
            {
                "phases": sched,
                "stats": {
                    "attempted": total,
                    "http_200": total - http_other - skipped,
                    "http_other": http_other,
                    "errors": 0,
                    "skipped_max_in_flight": skipped,
                },
            },
            f,
        )

    columns = [
        "height",
        "seconds_since_start",
        "interval_s",
        "round_used",
        "num_unique_txs",
        "num_duplicate_txs",
        "update_decided",
        "hs",
        "controller_mode",
        "verification_status",
    ]

    with open(
        f"{d}/analysis/per_height.csv",
        "w",
        newline="",
        encoding="utf-8",
    ) as f:
        writer = csv.writer(f)
        writer.writerow(columns)

        for i in range(n):
            writer.writerow(
                [
                    i + 3,
                    f"{i * interval:.2f}",
                    interval,
                    0,
                    int(100 * interval),
                    dup if i == 5 else 0,
                    "true" if i % 10 == 0 else "false",
                    0.5,
                    mode,
                    "verified",
                ]
            )

    with open(
        f"{d}/logs/chaos_events.log",
        "w",
        encoding="utf-8",
    ) as f:
        f.write(
            "t epoch=900.0 FAULT_APPLIED validator=5 (selftest)\n"
            "t epoch=901.0 FAULT_REMOVED validator=5 "
            "rules_removed=2 dropped_pkts_while_active=0\n"
            "t epoch=999.0 target=native SCHEDULE start_epoch=1000\n"
            f"t epoch={1000 + fault_at}.0 "
            "FAULT_APPLIED packet_loss_pct=20 validator=5\n"
            f"t epoch={1000 + fault_at}.1 "
            "FAULT_APPLIED packet_loss_pct=20 validator=6\n"
            f"t epoch=1020.0 FAULT_REMOVED validator=5 "
            f"tcp_port=1 rules_removed=2 "
            f"dropped_pkts_while_active={drop}\n"
            f"t epoch=1020.1 FAULT_REMOVED validator=6 "
            f"tcp_port=1 rules_removed=2 "
            f"dropped_pkts_while_active={drop}\n"
        )

    with open(
        f"{d}/logs/chaos_final_status.txt",
        "w",
        encoding="utf-8",
    ) as f:
        f.write(
            "validator-5: NO chaos rules active (clean)\n"
            "validator-6: NO chaos rules active (clean)\n"
        )

    return d


def rewrite(d, rows):
    with open(
        f"{d}/analysis/per_height.csv",
        "w",
        newline="",
        encoding="utf-8",
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=list(rows[0].keys()),
        )
        writer.writeheader()
        writer.writerows(rows)


def classify(d):
    process = subprocess.run(
        [
            sys.executable,
            os.path.join(ROOT, "scripts", "classify_run.py"),
            d,
        ],
        capture_output=True,
        text=True,
    )

    return process.returncode, json.loads(process.stdout)


# ============================================================
# CLASSIFICATION TESTS
# ============================================================

class Classify(unittest.TestCase):

    def test_valid(self):
        with tempfile.TemporaryDirectory() as t:
            rc, result = classify(
                mk_run(t, "fixed", "r1")
            )

            self.assertEqual(rc, 0, result)
            self.assertTrue(result["valid"])

    def test_new_slot_accounting_accepts_complete_zero_miss_run(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "slot_accounting_valid")
            path = Path(d) / "raw/traffic_manifest.json"
            traffic = json.loads(path.read_text())
            stats = traffic["stats"]
            scheduled = sum((b - a) * tps for a, b, tps in traffic["phases"])
            stats["scheduled_slots"] = scheduled
            stats["missed_schedule_slots"] = 0
            path.write_text(json.dumps(traffic))

            rc, result = classify(d)
            self.assertEqual(rc, 0, result)
            self.assertTrue(result["valid"])

    def test_new_slot_accounting_rejects_missed_slots(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "slot_accounting_missed")
            path = Path(d) / "raw/traffic_manifest.json"
            traffic = json.loads(path.read_text())
            stats = traffic["stats"]
            scheduled = sum((b - a) * tps for a, b, tps in traffic["phases"])
            stats["attempted"] -= 1
            stats["http_200"] -= 1
            stats["scheduled_slots"] = scheduled
            stats["missed_schedule_slots"] = 1
            path.write_text(json.dumps(traffic))

            rc, result = classify(d)
            self.assertEqual(rc, 1, result)
            self.assertTrue(any("missed" in reason for reason in result["invalid_reasons"]))

    def test_new_slot_accounting_rejects_mismatch(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "slot_accounting_mismatch")
            path = Path(d) / "raw/traffic_manifest.json"
            traffic = json.loads(path.read_text())
            stats = traffic["stats"]
            scheduled = sum((b - a) * tps for a, b, tps in traffic["phases"])
            stats["scheduled_slots"] = scheduled
            stats["missed_schedule_slots"] = 0
            stats["attempted"] -= 1
            stats["http_200"] -= 1
            path.write_text(json.dumps(traffic))

            rc, result = classify(d)
            self.assertEqual(rc, 1, result)
            self.assertTrue(any("accounting mismatch" in reason for reason in result["invalid_reasons"]))

    def test_mempool_warning_uses_recorded_5000_capacity(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "mempool_cap_5000")
            manifest_path = Path(d) / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["mempool_capacity_txs"] = 5000
            manifest_path.write_text(json.dumps(manifest))
            with open(Path(d) / "raw/mempool_samples.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["ok", "mempool_txs"])
                w.writerow(["1", "2500"])
            rc, result = classify(d)
            self.assertEqual(rc, 0, result)
            self.assertTrue(any("mempool peak 2500 >= 50% of 5000 cap" in x
                                for x in result["warnings"]))

    def test_mempool_warning_uses_recorded_10000_capacity(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "mempool_cap_10000")
            manifest_path = Path(d) / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["mempool_capacity_txs"] = 10000
            manifest_path.write_text(json.dumps(manifest))
            with open(Path(d) / "raw/mempool_samples.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["ok", "mempool_txs"])
                w.writerow(["1", "5000"])
            rc, result = classify(d)
            self.assertEqual(rc, 0, result)
            self.assertTrue(any("mempool peak 5000 >= 50% of 10000 cap" in x
                                for x in result["warnings"]))

    def test_legacy_manifest_defaults_to_5000_capacity(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "mempool_legacy_cap")
            with open(Path(d) / "raw/mempool_samples.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["ok", "mempool_txs"])
                w.writerow(["1", "2500"])
            rc, result = classify(d)
            self.assertEqual(rc, 0, result)
            self.assertTrue(any("mempool peak 2500 >= 50% of 5000 cap" in x
                                for x in result["warnings"]))

    def test_invalid_reasons(self):
        cases = {
            "verifier": dict(verify="FAIL"),
            "skipped": dict(skipped=3),
            "httpfail": dict(http_other=50),
            "nodrop": dict(drop=0),
            "fault_late": dict(fault_at=40),
        }

        for name, kwargs in cases.items():
            with self.subTest(case=name):
                with tempfile.TemporaryDirectory() as t:
                    rc, result = classify(
                        mk_run(t, "fixed", "r1", **kwargs)
                    )

                    self.assertEqual(rc, 1, name)
                    self.assertFalse(result["valid"])
                    self.assertTrue(
                        result["invalid_reasons"],
                        name,
                    )


    def test_nonzero_manifest_verifier_exit_code_is_invalid(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "verifier_rc")
            manifest_path = Path(d) / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["verifier_exit_code"] = 1
            manifest_path.write_text(json.dumps(manifest))

            rc, result = classify(d)
            self.assertEqual(rc, 1, result)
            self.assertFalse(result["valid"])

    def test_cleanup_failed_status_is_invalid(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "cleanup_failed")
            status_path = Path(d) / "status.json"
            status = json.loads(status_path.read_text())
            status["stage"] = "cleanup_failed"
            status["firewall_cleanup_verified"] = False
            status_path.write_text(json.dumps(status))

            rc, result = classify(d)
            self.assertEqual(rc, 1, result)
            self.assertFalse(result["valid"])

    def test_stall(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "r1")

            with open(
                f"{d}/analysis/per_height.csv",
                "r",
                newline="",
                encoding="utf-8",
            ) as f:
                rows = list(csv.DictReader(f))

            rows[7]["interval_s"] = "15"

            rewrite(d, rows)

            rc, result = classify(d)

            self.assertEqual(rc, 1)
            self.assertIn(
                "stall",
                " ".join(result["invalid_reasons"]),
            )

    def test_missing_height_and_mode_mismatch(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "r1")

            with open(
                f"{d}/analysis/per_height.csv",
                "r",
                newline="",
                encoding="utf-8",
            ) as f:
                rows = list(csv.DictReader(f))

            del rows[4]
            rewrite(d, rows)

            self.assertEqual(classify(d)[0], 1)

        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "r1")

            with open(
                f"{d}/analysis/per_height.csv",
                "r",
                newline="",
                encoding="utf-8",
            ) as f:
                rows = list(csv.DictReader(f))

            rows[2]["controller_mode"] = "adaptive_v3"

            rewrite(d, rows)

            rc, _result = classify(d)

            self.assertEqual(rc, 1)

    def test_duplicates_are_warning_not_invalid(self):
        with tempfile.TemporaryDirectory() as t:
            rc, result = classify(
                mk_run(t, "fixed", "r1", dup=3)
            )

            self.assertEqual(rc, 0)
            self.assertTrue(
                any(
                    "duplicate" in warning
                    for warning in result["warnings"]
                )
            )


# ============================================================
# AGGREGATION TESTS
# ============================================================

class Aggregate(unittest.TestCase):

    def run_agg(self, t, cls="research"):
        process = subprocess.run(
            [
                sys.executable,
                os.path.join(ROOT, "scripts", "aggregate_runs.py"),
                "--results",
                t,
                "--class",
                cls,
            ],
            capture_output=True,
            text=True,
        )

        self.assertEqual(
            process.returncode,
            0,
            process.stderr,
        )

        with open(
            f"{t}/analysis/aggregate_{cls}.json",
            "r",
            encoding="utf-8",
        ) as f:
            return json.load(f)

    def classify_all(self, t):
        for mode in ("fixed", "adaptive_v1", "adaptive_v3"):
            mode_dir = f"{t}/{mode}"

            if not os.path.isdir(mode_dir):
                continue

            for run_id in os.listdir(mode_dir):
                run_dir = f"{mode_dir}/{run_id}"

                _rc, result = classify(run_dir)

                with open(
                    f"{run_dir}/validity.json",
                    "w",
                    encoding="utf-8",
                ) as f:
                    json.dump(result, f)

    def test_inconclusive_small_n_and_class_separation(self):
        with tempfile.TemporaryDirectory() as t:
            for mode in (
                "fixed",
                "adaptive_v1",
                "adaptive_v3",
            ):
                mk_run(t, mode, "r1", cls="research")
                mk_run(t, mode, "p1", cls="pilot")

            self.classify_all(t)
            aggregate = self.run_agg(t)

            self.assertIn(
                "INCONCLUSIVE",
                aggregate["verdict"],
            )

            self.assertEqual(
                sum(
                    group["per_mode_n"].get("fixed", 0)
                    for group in aggregate["groups"]
                ),
                1,
            )  # Pilot runs must not be pooled with research runs.

    def test_invalid_run_excluded_with_reason(self):
        with tempfile.TemporaryDirectory() as t:
            mk_run(t, "fixed", "ok")
            mk_run(t, "fixed", "bad", skipped=5)

            self.classify_all(t)
            aggregate = self.run_agg(t)

            self.assertEqual(
                len(aggregate["excluded_runs"]),
                1,
            )

            self.assertIn(
                "client-side skips",
                aggregate["excluded_runs"][0]["reasons"][0],
            )

    def test_incompatible_protocols_not_pooled(self):
        with tempfile.TemporaryDirectory() as t:
            mk_run(t, "fixed", "a")

            mk_run(
                t,
                "adaptive_v3",
                "b",
                sched=[[0, 40, 50]],
            )

            self.classify_all(t)
            aggregate = self.run_agg(t)

            self.assertIn(
                "INCOMPATIBLE",
                aggregate["verdict"],
            )

    def test_n5_gives_statistics(self):
        with tempfile.TemporaryDirectory() as t:
            for mode, interval in (
                ("fixed", 1.2),
                ("adaptive_v3", 1.1),
            ):
                for k in range(5):
                    mk_run(
                        t,
                        mode,
                        f"r{k}",
                        interval=interval + 0.01 * k,
                    )

            self.classify_all(t)
            aggregate = self.run_agg(t)

            self.assertNotIn(
                "INCONCLUSIVE",
                aggregate["verdict"],
            )

            matching_rows = [
                row
                for row in aggregate["rows"]
                if row["mode"] == "adaptive_v3"
                and row["metric"] == "mean_block_interval_s"
            ]

            row = matching_rows[0]

            self.assertEqual(row["n"], 5)
            self.assertIsNotNone(
                row["hedges_g_vs_fixed"]
            )
            self.assertLess(
                row["perm_p_vs_fixed"],
                0.05,
            )


# ============================================================
# COLLECTOR TESTS
# ============================================================

class Collector(unittest.TestCase):

    def test_numeric_first_attribute_decoding(self):
        self.assertEqual(A.decode_attr("2726"), "2726")
        self.assertEqual(A.decode_attr("1000"), "1000")
        self.assertEqual(A.decode_attr("0.500000"), "0.500000")
        self.assertEqual(A.decode_attr("true"), "true")
        self.assertEqual(A.decode_attr("LOW"), "LOW")

    def test_columns_are_stable_and_separate_target_from_effective(self):
        for column in (
            "target_message_delay_ms",
            "app_bookkeeping_effective_message_delay_ms",
            "rpc_verified_effective_message_delay_ms",
            "verification_status",
            "num_unique_txs",
            "num_duplicate_txs",
        ):
            self.assertIn(column, A.COLS)

        self.assertEqual(
            len(A.COLS),
            len(set(A.COLS)),
        )

        self.assertNotIn("applied", A.COLS)

    def collect_one(
        self,
        verification=None,
        app_md: Optional[str] = "1000",
        app_pr: Optional[str] = "500",
        ):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from unittest.mock import patch

        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)

        stamp = datetime(
            2026, 1, 1, tzinfo=timezone.utc
        ).isoformat()

        def block():
            return {
                "header": {"time": stamp},
                "data": {"txs": []},
                "last_commit": {"round": 0},
            }

        def fake_rpc(base, path, timeout=15):
            if path.startswith("/block?height="):
                return {"block": block()}

            if path.startswith("/block_results?height="):
                attributes = []

                if app_md is not None:
                    attributes.append(
                        {
                            "key": "effective_message_delay_ms",
                            "value": str(app_md),
                        }
                    )

                if app_pr is not None:
                    attributes.append(
                        {
                            "key": "effective_precision_ms",
                            "value": str(app_pr),
                        }
                    )

                return {
                    "finalize_block_events": [
                        {
                            "type": "entropychain",
                            "attributes": attributes,
                        }
                    ]
                }

            raise AssertionError(
                f"Unexpected mocked RPC path: {path}"
            )

        verification_csv = ""

        if verification is not None:
            verification_csv = os.path.join(
                td.name,
                "verification.csv",
            )

            fields = [
                "height",
                "rpc_effective_message_delay_ns",
                "rpc_effective_precision_ns",
                "all_validators_agree",
                "update_returned",
                "decision_returned_ns",
            ]

            with open(
                verification_csv,
                "w",
                newline="",
                encoding="utf-8",
            ) as f:
                writer = csv.DictWriter(
                    f,
                    fieldnames=fields,
                )

                writer.writeheader()
                writer.writerow(
                    {
                        "height": 2,
                        **verification,
                    }
                )

        output_csv = os.path.join(
            td.name,
            "per_height.csv",
        )

        args = SimpleNamespace(
            rpc="http://mock",
            end_height=2,
            start_height=2,
            verification_csv=verification_csv,
            label="test",
            t0_epoch=1767225600.0,
            out=output_csv,
        )

        with patch.object(
            A,
            "rpc_get",
            side_effect=fake_rpc,
        ):
            A.cmd_collect(args)

        with open(
            output_csv,
            "r",
            newline="",
            encoding="utf-8",
        ) as f:
            return list(csv.DictReader(f))[0]

    def test_missing_verification_record_is_unverified(self):
        row = self.collect_one()

        self.assertEqual(
            row["verification_status"],
            "unverified",
        )

        self.assertEqual(
            row["rpc_verified_effective_message_delay_ms"],
            "",
        )

    def test_matching_verification_record_is_verified(self):
        row = self.collect_one(
            {
                "rpc_effective_message_delay_ns": 1_000_000_000,
                "rpc_effective_precision_ns": 500_000_000,
                "all_validators_agree": "True",
                "update_returned": "False",
                "decision_returned_ns": "",
            }
        )

        self.assertEqual(
            row["verification_status"],
            "verified",
        )

        self.assertEqual(
            row["rpc_verified_effective_message_delay_ms"],
            "1000",
        )

        self.assertEqual(
            row["rpc_verified_effective_precision_ms"],
            "500",
        )

    def test_rpc_application_mismatch_is_not_verified(self):
        row = self.collect_one(
            {
                "rpc_effective_message_delay_ns": 1_100_000_000,
                "rpc_effective_precision_ns": 500_000_000,
                "all_validators_agree": "True",
                "update_returned": "False",
                "decision_returned_ns": "",
            }
        )

        self.assertEqual(
            row["verification_status"],
            "app_rpc_mismatch",
        )

    def test_validator_disagreement_is_not_verified(self):
        row = self.collect_one(
            {
                "rpc_effective_message_delay_ns": 1_000_000_000,
                "rpc_effective_precision_ns": 500_000_000,
                "all_validators_agree": "False",
                "update_returned": "False",
                "decision_returned_ns": "",
            }
        )

        self.assertEqual(
            row["verification_status"],
            "app_rpc_mismatch",
        )

    def test_missing_application_bookkeeping_values_do_not_verify(self):
        row = self.collect_one(
            app_md=None,
            app_pr=None,
            verification={
                "rpc_effective_message_delay_ns": 1_000_000_000,
                "rpc_effective_precision_ns": 500_000_000,
                "all_validators_agree": "True",
                "update_returned": "False",
                "decision_returned_ns": "",
            },
        )

        self.assertEqual(
            row["verification_status"],
            "app_rpc_mismatch",
        )


# ============================================================
# FAULT-EVIDENCE TESTS
# ============================================================

class FaultEvidence(unittest.TestCase):

    def test_selftest_lines_alone_do_not_evidence_the_fault(self):
        with tempfile.TemporaryDirectory() as t:
            d = mk_run(t, "fixed", "r1")

            with open(
                f"{d}/logs/chaos_events.log",
                "w",
                encoding="utf-8",
            ) as f:
                f.write(
                    "t epoch=900.0 FAULT_APPLIED validator=5\n"
                    "t epoch=900.1 FAULT_APPLIED validator=6\n"
                    "t epoch=901.0 FAULT_REMOVED validator=5 "
                    "rules_removed=2 dropped_pkts_while_active=9\n"
                    "t epoch=901.1 FAULT_REMOVED validator=6 "
                    "rules_removed=2 dropped_pkts_while_active=9\n"
                )

            rc, result = classify(d)

            self.assertEqual(rc, 1)

            self.assertIn(
                "SCHEDULE",
                " ".join(result["invalid_reasons"]),
            )

    def test_actual_fault_window_recorded(self):
        with tempfile.TemporaryDirectory() as t:
            rc, result = classify(
                mk_run(t, "fixed", "r1")
            )

            self.assertEqual(rc, 0, result)

            self.assertAlmostEqual(
                result["fault_actual"]["offset_start_s"],
                10,
                delta=1,
            )


if __name__ == "__main__":
    unittest.main()