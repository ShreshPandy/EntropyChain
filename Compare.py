#!/usr/bin/env python3
"""Matched fixed-vs-adaptive comparison from per_height.csv (strictly valid runs only).
Usage: python3 compare.py FIXED_DIR:ADAPTIVE_DIR [FIXED_DIR:ADAPTIVE_DIR ...]
Phases follow the scenario: stable 0-100 s, stress 100-150 s, recovery 150-220 s (seconds_since_start)."""
import csv, sys, math, statistics as st
PH = {"all": (0, 220), "stable": (0, 100), "stress": (100, 150), "recovery": (150, 220)}
def num(x):
    try: return float(x)
    except: return float("nan")
def load(d):
    return [r for r in csv.DictReader(open(d + "/analysis/per_height.csv"))]
def metrics(rows):
    out = {}
    for name, (a, b) in PH.items():
        R = [r for r in rows if a <= num(r["seconds_since_start"]) < b]
        n = len(R); txs = sum(num(r["num_txs"]) for r in R)
        iv = sorted(v for v in (num(r["interval_s"]) for r in R) if v == v)
        lat = [v for v in (num(r["self_reported_median_latency_ms"]) for r in R) if v == v]
        rc = sum(1 for r in R if num(r["round_used"]) > 0)
        out[name] = {"blocks": n, "tps": txs / (b - a), "interval_mean_s": st.mean(iv) if iv else float("nan"),
                     "interval_p95_s": iv[int(.95 * (len(iv) - 1))] if iv else float("nan"),
                     "latency_mean_ms": st.mean(lat) if lat else float("nan"),
                     "round_change_rate": rc / n if n else float("nan"),
                     "hs_mean": st.mean([num(r["hs"]) for r in R]) if R else float("nan")}
    return out
pairs = [p.split(":") for p in sys.argv[1:]]
res = []
for fd, ad in pairs:
    res.append((metrics(load(fd)), metrics(load(ad)), fd, ad))
keys = ["blocks", "tps", "interval_mean_s", "interval_p95_s", "latency_mean_ms", "round_change_rate", "hs_mean"]
T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571}
for ph in PH:
    print(f"\n=== phase: {ph} {PH[ph]}  (adaptive minus fixed, per matched pair) ===")
    print(f"{'metric':20s}{'fixed mean':>12s}{'adaptive mean':>14s}{'mean diff':>11s}{'95% CI (t)':>22s}  pair diffs")
    for k in keys:
        F = [f[ph][k] for f, a, _, _ in res]; A = [a[ph][k] for f, a, _, _ in res]
        D = [a - f for f, a in zip(F, A)]
        n = len(D); m = st.mean(D)
        if n > 1:
            h = T95.get(n - 1, 1.96) * st.stdev(D) / math.sqrt(n); ci = f"[{m-h:+.3f}, {m+h:+.3f}]"
        else: ci = "n/a"
        print(f"{k:20s}{st.mean(F):12.3f}{st.mean(A):14.3f}{m:+11.3f}{ci:>22s}  " + " ".join(f"{d:+.3f}" for d in D))
print(f"\nn pairs = {len(res)}. With n<=3 the confidence intervals are very wide: treat as exploratory, not as evidence of an effect.")
