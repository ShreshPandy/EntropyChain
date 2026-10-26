#!/usr/bin/env python3
"""write_manifest.py - writes <out>/manifest.json atomically (shared by the native and Docker runners)."""
import argparse, glob, hashlib, json, os
ap = argparse.ArgumentParser()
for k in ("out", "mode", "run-id", "phases", "start-ts", "end-ts", "genesis-hash", "run-class", "config-hash", "ready-utc", "go-version", "testbed"): ap.add_argument("--" + k, required=True)
for k in ("seed", "max-in-flight", "fault", "t0", "verifier-rc", "start-height", "end-height", "tx-size", "mempool-capacity"): ap.add_argument("--" + k, type=int, required=True)
for k in ("fault-start", "fault-end"): ap.add_argument("--" + k, type=float, required=True)
a = ap.parse_args()
cfg = json.load(open(f"{a.out}/raw/controller_config.json"))
here = os.path.dirname(os.path.abspath(__file__)); repo = os.path.dirname(here)
env = {l.split("=", 1)[0]: l.split("=", 1)[1].strip().strip('"') for l in open(f"{repo}/experiments/canonical.env") if "=" in l and not l.startswith("#")}
srcs = sorted(glob.glob(f"{repo}/app/*.go") + [f"{repo}/main.go", f"{repo}/go.mod", f"{repo}/go.sum"])
src = hashlib.sha256(b"".join(open(p, "rb").read() for p in srcs if os.path.exists(p))).hexdigest()
m = {"schema_version": 2, "experiment_id": a.run_id, "run_class": a.run_class, "mode": a.mode, "seed": a.seed, "chain_id": env.get("CHAIN_ID"),
     "cometbft_version": cfg["cometbft_version"], "app_version": cfg["app_version"], "go_toolchain_in_runner_env": a.go_version, "canonical_go_version": env.get("GO_VERSION"),
     "source_sha256": src, "config_hash": a.config_hash, "genesis_hash": a.genesis_hash, "validator_count": int(env.get("NUM_VALIDATORS", 7)), "validator_power": int(env.get("VALIDATOR_POWER", 100)),
     "initial_message_delay": f"{env['INITIAL_MESSAGE_DELAY_MS']}ms", "initial_precision": f"{env['INITIAL_PRECISION_MS']}ms", "testbed": a.testbed,
     "workload_schedule": [list(map(float, c.split(":"))) for c in a.phases.split(",")], "tx_size_bytes": a.tx_size, "max_in_flight": a.max_in_flight,
     "fault_model": "p2p_packet_loss (iptables random drop, INPUT+OUTPUT, tcp)" if a.fault else "none", "fault_percentage": 20 if a.fault else 0,
     "fault_start_s": a.fault_start if a.fault else None, "fault_end_s": a.fault_end if a.fault else None, "affected_validators": [5, 6] if a.fault else [],
     "controller_config": cfg["config"], "controller_env_overrides": cfg["env_overrides"], "ready_utc": a.ready_utc, "schedule_t0_epoch": a.t0,
     "start_time": a.start_ts, "end_time": a.end_ts, "start_height": a.start_height, "end_height": a.end_height, "verifier_exit_code": a.verifier_rc,
     "verification_report": "verification/verify_tier1.json",
     "mempool_capacity_txs": a.mempool_capacity}
json.dump(m, open(f"{a.out}/manifest.json.tmp", "w"), indent=2); os.replace(f"{a.out}/manifest.json.tmp", f"{a.out}/manifest.json")
