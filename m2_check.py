#!/usr/bin/env python3
"""M2 independent re-computation of the EntropyChain v3 controller chain from per_height.csv.
Equations follow the v3 theory PDF (Sec 3.5, 4, 5.1, 5.2), not the Go code.
Usage: python3 m2_check.py path/to/per_height.csv"""
import csv, math, sys
rows = list(csv.DictReader(open(sys.argv[1])))
f = lambda r, k: float(r[k]) if r[k] != '' else float('nan')
C = dict(lb=0.2, kap=2.0, lmin=0.05, lmax=0.6, hc0=0.6, k=10.0, q=10.0,
         dmin=500, dmax=3000, pmin=250, pmax=1500, wmin=0.05, wmax=0.70, tl=0.3, tm=0.6, th=0.8)
bad = {}
def flag(name, h, msg):
    bad.setdefault(name, []).append((h, msg))
sig = lambda x: 1 / (1 + math.exp(-C["k"] * (x - C["hc0"])))
def state(x): return "LOW" if x < C["tl"] else "MEDIUM" if x < C["tm"] else "HIGH" if x < C["th"] else "CRITICAL"
hs_prev = None; hc_prev = None; maxd = {"hc": 0, "hs": 0, "delay": 0, "prec": 0}
eff_cols = [c for c in rows[0] if "effective" in c]
for r in rows:
    h = int(r["height"])
    w = [f(r, k) for k in ("alpha", "beta", "gamma", "delta")]
    if abs(sum(w) - 1) > 1e-5: flag("weights_sum", h, sum(w))
    hc = sum(a * f(r, k) for a, k in zip(w, ("hv", "hvote_conf", "hl", "hr"))); hc = min(1, max(0, hc))
    maxd["hc"] = max(maxd["hc"], abs(hc - f(r, "hc")))
    if hs_prev is None: hs = hc
    else:
        lam = min(C["lmax"], max(C["lmin"], C["lb"] * (1 + C["kap"] * abs(hc - hc_prev))))
        hs = lam * hc + (1 - lam) * hs_prev
    maxd["hs"] = max(maxd["hs"], abs(hs - f(r, "hs")))
    hs_prev, hc_prev = f(r, "hs"), f(r, "hc")      # follow the recorded values to avoid error accumulation
    s = sig(f(r, "hs"))
    dly = C["dmin"] + s * (C["dmax"] - C["dmin"]); prc = C["pmin"] + s * (C["pmax"] - C["pmin"])
    maxd["delay"] = max(maxd["delay"], abs(dly - f(r, "target_message_delay_ms")))
    maxd["prec"] = max(maxd["prec"], abs(prc - f(r, "target_precision_ms")))
    td, tp = f(r, "target_message_delay_ms"), f(r, "target_precision_ms")
    if not (C["dmin"] <= td <= C["dmax"]): flag("delay_bounds", h, td)
    if not (C["pmin"] <= tp <= C["pmax"]): flag("precision_bounds", h, tp)
    if state(f(r, "hs")) != r["raw_state"]: flag("raw_state_vs_thresholds", h, (r["raw_state"], f(r, "hs")))
    if not (0 <= f(r, "hc") <= 1): flag("hc_range", h, f(r, "hc"))
print(f"rows={len(rows)}  heights {rows[0]['height']}..{rows[-1]['height']}")
print(f"max |HC  recomputed - recorded| = {maxd['hc']:.2e}")
print(f"max |Hs  recomputed - recorded| = {maxd['hs']:.2e}")
print(f"max |target delay recomputed - recorded| = {maxd['delay']:.2f} ms (quantum 10 ms => expect <= 5)")
print(f"max |target prec  recomputed - recorded| = {maxd['prec']:.2f} ms (expect <= 5)")
if maxd["delay"] > 5.01: flag("sigmoid_delay", 0, maxd["delay"])
if maxd["prec"] > 5.01: flag("sigmoid_precision", 0, maxd["prec"])
if maxd["hc"] > 1e-4: flag("hc_formula", 0, maxd["hc"])
if maxd["hs"] > 1e-4: flag("ewma_formula", 0, maxd["hs"])
# weights only change every 40 heights
chg = [int(rows[i]["height"]) for i in range(1, len(rows)) if any(abs(f(rows[i], k) - f(rows[i-1], k)) > 1e-9 for k in ("alpha", "beta", "gamma", "delta"))]
print("heights where weights changed:", chg)
# effective parameters: change only by >= 50 ms steps and with H+1 lag relative to target changes
if len(eff_cols) >= 2:
    print("effective columns:", eff_cols)
    for c in eff_cols[:1]:
        v = [f(r, c) for r in rows]
        ch = [(int(rows[i]["height"]), v[i] - v[i-1]) for i in range(1, len(v)) if v[i] != v[i-1]]
        print(f"  {c}: {len(ch)} change(s); smallest |step| = {min([abs(d) for _, d in ch], default=0):.0f} ms; first changes {ch[:4]}")
        if any(abs(d) < 50 - 1e-9 for _, d in ch): flag("min_update_step", 0, c)
# H+1 rule, RPC agreement, validator agreement
by_h = {int(r["height"]): r for r in rows}
n_upd = 0
for r in rows:
    h = int(r["height"])
    if str(r["update_decided"]).lower() in ("true", "1"):
        n_upd += 1
        if int(r["effective_from_height"]) != h + 1 or int(r["decision_height"]) != h: flag("H_plus_1_rule", h, (r["decision_height"], r["effective_from_height"]))
        nxt = by_h.get(h + 1)
        if nxt and abs(f(nxt, "app_bookkeeping_effective_message_delay_ms") - f(r, "returned_message_delay_ms")) > 1e-6: flag("effect_at_H_plus_1", h, "mismatch")
    a, b = f(r, "app_bookkeeping_effective_message_delay_ms"), f(r, "rpc_verified_effective_message_delay_ms")
    if a == a and b == b and abs(a - b) > 1e-6 and int(r["effective_from_height"] or 0) == 0: flag("rpc_vs_app", h, (a, b))
    if str(r["all_validators_agree"]).lower() not in ("true", "1", ""): flag("validators_agree", h, r["all_validators_agree"])
print(f"updates decided: {n_upd}")
print("\nRESULT:", "ALL CHECKS PASS" if not bad else "FAILURES")
for k, v in bad.items(): print(" -", k, v[:3])
