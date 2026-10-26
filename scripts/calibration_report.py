#!/usr/bin/env python3
"""Evaluate calibration steps under <dir>/fixed/cal_<N>tps/ and write a measured verdict. No numbers are invented."""
import csv, glob, json, os, re, sys
d = sys.argv[1]; MEMPOOL_CAP = int(os.environ.get("MEMPOOL_CAP", 5000))
res = []
for run in sorted(glob.glob(f"{d}/fixed/cal_*tps"), key=lambda p: int(re.search(r"cal_(\d+)tps", p).group(1))):
    tps = int(re.search(r"cal_(\d+)tps", run).group(1))
    T = list(csv.DictReader(open(f"{run}/raw/traffic_send_log.csv")))
    P = list(csv.DictReader(open(f"{run}/analysis/per_height.csv")))
    M = [r for r in csv.DictReader(open(f"{run}/raw/mempool_samples.csv")) if r["ok"] == "1" and r["mempool_txs"] != ""] if os.path.exists(f"{run}/raw/mempool_samples.csv") else []
    ok = sum(1 for r in T if r["http_status"] == "200"); fail = sum(1 for r in T if r["http_status"] not in ("200",))
    committed = sum(int(r["num_txs"]) for r in P if r["num_txs"] != "")
    iv = [float(r["interval_s"]) for r in P if r["interval_s"]]
    mp = max((int(r["mempool_txs"]) for r in M), default=None)
    row = {"target_tps": tps, "attempts": len(T), "http_200": ok, "http_failures_or_skips": fail, "failure_rate": fail / len(T) if T else None,
           "committed_txs_in_window": committed, "committed_over_accepted": committed / ok if ok else None,
           "max_block_interval_s": max(iv) if iv else None, "mean_block_interval_s": sum(iv) / len(iv) if iv else None,
           "mempool_peak_txs": mp, "mempool_cap": MEMPOOL_CAP}
    row["sustainable"] = bool(T and row["failure_rate"] < 0.01 and (row["max_block_interval_s"] or 99) <= 10 and (mp is None or mp < 0.5 * MEMPOOL_CAP) and (row["committed_over_accepted"] or 0) >= 0.95)
    res.append(row)
best = max((r["target_tps"] for r in res if r["sustainable"]), default=None)
print(json.dumps({"environment_note": "measured on the machine that ran this script; re-run on the target host before authoritative experiments", "steps": res, "max_sustainable_tps_measured": best}, indent=2))
