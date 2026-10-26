#!/usr/bin/env python3
"""sample_metrics.py - 1 Hz sampler of chain height + mempool occupancy on every validator.
Writes a CSV (epoch, host, height, n_txs, total_bytes, ok). Stops on SIGTERM/SIGINT or --duration."""
import argparse, csv, json, signal, sys, time, urllib.request

def get(url, t=2):
    with urllib.request.urlopen(url, timeout=t) as r:
        return json.load(r)["result"]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hosts", default=",".join(f"127.0.0.1:{26657+i}" for i in range(7)))
    ap.add_argument("--out", required=True); ap.add_argument("--interval", type=float, default=1.0); ap.add_argument("--duration", type=float, default=0)
    a = ap.parse_args()
    hosts = [h if h.startswith("http") else "http://" + h for h in a.hosts.split(",")]
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1)); signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    t_end = time.time() + a.duration if a.duration else float("inf")
    with open(a.out, "w", newline="") as f:
        w = csv.writer(f); w.writerow(["t_epoch", "host", "height", "mempool_txs", "mempool_bytes", "ok"]); f.flush()
        while not stop and time.time() < t_end:
            t = time.time()
            for h in hosts:
                try:
                    st = get(h + "/status"); mp = get(h + "/num_unconfirmed_txs")
                    w.writerow([f"{t:.3f}", h, st["sync_info"]["latest_block_height"], mp["n_txs"], mp["total_bytes"], 1])
                except Exception:
                    w.writerow([f"{t:.3f}", h, "", "", "", 0])
            f.flush()
            time.sleep(max(0, a.interval - (time.time() - t)))

if __name__ == "__main__":
    main()
