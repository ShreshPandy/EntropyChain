#!/usr/bin/env python3
"""aggregate_runs.py - across-run analysis. The EXPERIMENTAL UNIT IS ONE WHOLE RUN (never one block).

  aggregate_runs.py --results results --class research|pilot|smoke [--out results/analysis/aggregate_<class>.json]

Inclusion (predeclared): manifest.run_class == requested class AND validity.valid == true AND manifest.schema_version >= 2.
Runs of other classes, invalid runs and historical (pre-schema-2) runs are NEVER pooled; invalid runs are listed with reasons.
Per-run metrics are computed first; then per mode: n, mean, sd, median, min/max, 95% CI (Student t), and versus `fixed`:
Hedges' g with an approximate CI-free point estimate and a two-sided permutation test on the difference in means
(exact when the number of splits <= 20000, otherwise seeded Monte Carlo, seed 12345). n < 5 per mode => INCONCLUSIVE.
Matched-protocol check: all included runs must share workload_schedule, fault model/window, tx size, max_in_flight and genesis_hash
(otherwise they are reported as incompatible groups and not compared)."""
import argparse, csv, glob, itertools, json, math, os, random, statistics, sys

T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086, 25: 2.060, 30: 2.042}
def tcrit(df):
    if df < 1: return None
    if df in T975: return T975[df]
    ks = sorted(T975); lo = max([k for k in ks if k < df], default=1); hi = min([k for k in ks if k > df], default=30)
    return T975[hi] if df > 30 else T975[lo]
def pct(v, q):
    v = sorted(v); return v[min(len(v) - 1, int(q * (len(v) - 1) + .5))]
def fl(x):
    try: return float(x)
    except (TypeError, ValueError): return None

def run_metrics(d, man):
    rows = list(csv.DictReader(open(f"{d}/analysis/per_height.csv")))
    iv = [fl(r["interval_s"]) for r in rows if fl(r["interval_s"])]
    rounds = [int(float(r["round_used"])) for r in rows if r["round_used"] != ""]
    uniq = sum(int(r["num_unique_txs"]) for r in rows if r.get("num_unique_txs") not in ("", None))
    t = [fl(r["seconds_since_start"]) for r in rows]; span = (t[-1] - t[0]) if len(t) > 1 else None
    fs, fe = man.get("fault_start_s"), man.get("fault_end_s")
    def win(a, b):
        sel = [r for r in rows if fl(r["seconds_since_start"]) is not None and a <= fl(r["seconds_since_start"]) < b and fl(r["interval_s"])]
        return (sum(int(r["num_unique_txs"]) for r in sel) / sum(fl(r["interval_s"]) for r in sel)) if sel else None
    tm = json.load(open(f"{d}/raw/traffic_manifest.json"))["stats"]
    m = {"mean_block_interval_s": statistics.mean(iv) if iv else None, "p95_block_interval_s": pct(iv, .95) if iv else None, "max_block_interval_s": max(iv) if iv else None,
         "round_change_rate": (sum(1 for x in rounds if x > 0) / len(rounds)) if rounds else None,
         "committed_unique_tps_overall": uniq / span if span else None,
         "committed_unique_tps_in_fault_window": win(fs, fe) if fs is not None else None,
         "committed_unique_tps_outside_fault_window": None,
         "synchrony_updates_decided": sum(1 for r in rows if r["update_decided"] == "true"),
         "http_failure_rate": (tm["http_other"] + tm["errors"]) / tm["attempted"] if tm["attempted"] else None,
         "mean_hs": statistics.mean([fl(r["hs"]) for r in rows if fl(r["hs"]) is not None]) if rows else None}
    if fs is not None and span:
        inside = [r for r in rows if fl(r["seconds_since_start"]) is not None and fs <= fl(r["seconds_since_start"]) < fe and fl(r["interval_s"])]
        outside = [r for r in rows if r not in inside and fl(r["interval_s"])]
        if outside: m["committed_unique_tps_outside_fault_window"] = sum(int(r["num_unique_txs"]) for r in outside) / sum(fl(r["interval_s"]) for r in outside)
    return m

def desc(vals):
    v = [x for x in vals if x is not None]; n = len(v)
    if not n: return {"n": 0}
    mean = statistics.mean(v); sd = statistics.stdev(v) if n > 1 else None
    ci = (mean - tcrit(n - 1) * sd / math.sqrt(n), mean + tcrit(n - 1) * sd / math.sqrt(n)) if n > 1 else None
    return {"n": n, "mean": mean, "sd": sd, "median": statistics.median(v), "min": min(v), "max": max(v), "ci95": ci}

def hedges_g(a, b):
    if len(a) < 2 or len(b) < 2: return None
    sp = math.sqrt(((len(a) - 1) * statistics.variance(a) + (len(b) - 1) * statistics.variance(b)) / (len(a) + len(b) - 2))
    if sp == 0: return None
    j = 1 - 3 / (4 * (len(a) + len(b)) - 9)
    return j * (statistics.mean(a) - statistics.mean(b)) / sp

def perm_p(a, b):
    if len(a) < 2 or len(b) < 2: return None
    obs = abs(statistics.mean(a) - statistics.mean(b)); pool = a + b; n = len(a)
    from math import comb
    if comb(len(pool), n) <= 20000:
        cnt = tot = 0
        for idx in itertools.combinations(range(len(pool)), n):
            s = set(idx); x = [pool[i] for i in s]; y = [pool[i] for i in range(len(pool)) if i not in s]
            tot += 1; cnt += abs(statistics.mean(x) - statistics.mean(y)) >= obs - 1e-12
        return cnt / tot
    rng = random.Random(12345); cnt = 0; N = 20000
    for _ in range(N):
        rng.shuffle(pool); cnt += abs(statistics.mean(pool[:n]) - statistics.mean(pool[n:])) >= obs - 1e-12
    return (cnt + 1) / (N + 1)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--results", default="results"); ap.add_argument("--class", dest="cls", required=True); ap.add_argument("--out", default="")
    a = ap.parse_args()
    dirs = sorted(set(glob.glob(f"{a.results}/*/*/manifest.json") + glob.glob(f"{a.results}/validation/smoke/*/*/manifest.json")))
    included, excluded = [], []
    for mp in dirs:
        d = os.path.dirname(mp)
        try: man = json.load(open(mp))
        except Exception: continue
        if man.get("mode") not in ("fixed", "adaptive_v1", "adaptive_v3"): continue
        if man.get("run_class") != a.cls: continue
        try: val = json.load(open(f"{d}/validity.json"))
        except Exception: val = {"valid": False, "invalid_reasons": ["validity.json missing"]}
        if man.get("schema_version", 1) < 2: excluded.append({"run": f"{man['mode']}/{man['experiment_id']}", "reasons": ["historical schema (<2)"]}); continue
        if not val["valid"]: excluded.append({"run": f"{man['mode']}/{man['experiment_id']}", "reasons": val["invalid_reasons"]}); continue
        try: included.append((man, run_metrics(d, man)))
        except Exception as e: excluded.append({"run": f"{man['mode']}/{man['experiment_id']}", "reasons": [f"metrics failed: {e}"]})
    proto = lambda m: json.dumps([m["workload_schedule"], m["fault_model"], m["fault_start_s"], m["fault_end_s"], m["tx_size_bytes"], m["max_in_flight"], m["genesis_hash"]], sort_keys=True)
    groups = {}
    for man, met in included: groups.setdefault(proto(man), []).append((man, met))
    metrics = ["mean_block_interval_s", "p95_block_interval_s", "round_change_rate", "committed_unique_tps_overall", "committed_unique_tps_in_fault_window", "committed_unique_tps_outside_fault_window", "synchrony_updates_decided", "http_failure_rate", "mean_hs"]
    rows = []; out_groups = []
    for key, g in groups.items():
        by = {}
        for man, met in g: by.setdefault(man["mode"], []).append(met)
        for mode in ("fixed", "adaptive_v1", "adaptive_v3"):
            for k in metrics:
                vals = [m[k] for m in by.get(mode, [])]
                r = {"mode": mode, "metric": k, **desc(vals)}
                if mode != "fixed" and by.get("fixed"):
                    A = [x for x in vals if x is not None]; B = [m[k] for m in by["fixed"] if m[k] is not None]
                    r["hedges_g_vs_fixed"] = hedges_g(A, B); r["perm_p_vs_fixed"] = perm_p(A, B)
                rows.append(r)
        out_groups.append({"protocol": json.loads(key), "runs": [f"{m['mode']}/{m['experiment_id']}" for m, _ in g], "per_mode_n": {k: len(v) for k, v in by.items()}})
    def counts(g):
        c = {}
        for m, _ in g: c[m["mode"]] = c.get(m["mode"], 0) + 1
        return c
    if not included: verdict = f"No valid '{a.cls}' runs available: nothing to compare."
    elif len(groups) > 1: verdict = "INCOMPATIBLE PROTOCOLS: included runs do not share one matched protocol; reported per group, not pooled."
    else:
        c = counts(next(iter(groups.values())))
        if "fixed" not in c: verdict = f"NO FIXED BASELINE among valid runs (n per mode: {c}): no comparison possible."
        elif min(c.values()) < 5: verdict = f"INCONCLUSIVE: fewer than 5 valid matched runs for at least one mode (n per mode: {c}). Descriptive statistics only; no inferential claim."
        else: verdict = f"n>=5 per mode present ({c}): inferential statistics are reported, but one machine and one fault model still limit generalisation."
    out = {"class": a.cls, "criteria": "included = run_class match AND validity.valid AND schema_version>=2", "verdict": verdict, "groups": out_groups, "rows": rows, "excluded_runs": excluded,
           "experimental_unit": "one whole run"}
    path = a.out or f"{a.results}/analysis/aggregate_{a.cls}.json"; os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(out, open(path + ".tmp", "w"), indent=2); os.replace(path + ".tmp", path)
    print(json.dumps({"written": path, "included": len(included), "excluded": len(excluded), "verdict": verdict}))

if __name__ == "__main__":
    main()
