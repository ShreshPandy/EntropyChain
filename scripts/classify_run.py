#!/usr/bin/env python3
"""classify_run.py <run_dir> - PREDECLARED validity criteria (criteria_version 1). Exit 0 = valid, 1 = invalid.
A run is INVALID (never silently dropped; it stays on disk with the reasons) if any of:
  V1 verifier did not PASS (or fixed arm saw a Synchrony update)        V2 not all validators ready / mode mismatch recorded
  V3 fault planned but not verifiably applied to both validators AND removed with a clean final state
  V4 workload accounting broken: client-side skips (max-in-flight) > 0, or HTTP failure rate > 1%, or attempts != scheduled
  V5 a stall: any block interval > 10 s                                  V6 per-height data incomplete (missing heights) or controller_mode != requested
Warnings (reported, not invalidating): mempool peak >= 50% of cap, duplicate committed txs, committed < 95% of accepted, unverified tail rows."""
import csv, json, os, re, sys
run = sys.argv[1]
inv, warn = [], []
def load(p, d=None):
    try: return json.load(open(os.path.join(run, p)))
    except Exception: return d
man = load("manifest.json"); ver = load("verification/verify_tier1.json"); st = load("status.json", {})
if not man: print(json.dumps({"criteria_version": 1, "valid": False, "invalid_reasons": ["manifest.json missing"], "warnings": []}, indent=2)); sys.exit(1)
if not ver or ver.get("result") != "PASS": inv.append(f"V1 independent verifier did not PASS ({(ver or {}).get('failures', [{}])[0].get('reason', 'no report') if ver else 'no report'})")
vrc = man.get("verifier_exit_code")
if vrc is not None and vrc != 0:
    inv.append(f"V1 manifest verifier_exit_code={vrc} (expected 0)")
stage = st.get("stage")
if stage in ("cleanup_failed", "failed"):
    inv.append(f"V2 run status stage={stage}")
if st.get("firewall_cleanup_verified") is False:
    inv.append("V3 firewall cleanup explicitly reported unverified")
if st.get("validators_ready") != man["validator_count"]: inv.append(f"V2 validators_ready={st.get('validators_ready')} != {man['validator_count']}")
rows = list(csv.DictReader(open(os.path.join(run, "analysis/per_height.csv")))) if os.path.exists(os.path.join(run, "analysis/per_height.csv")) else []
if not rows: inv.append("V6 per_height.csv missing or empty")
else:
    hs = [int(r["height"]) for r in rows]
    if hs != list(range(hs[0], hs[0] + len(hs))): inv.append("V6 missing or duplicate heights in per_height.csv")
    if any(r["controller_mode"] != man["mode"] for r in rows if r["controller_mode"]): inv.append("V6 telemetry controller_mode differs from requested mode")
    iv = [float(r["interval_s"]) for r in rows if r["interval_s"]]
    if iv and max(iv) > 10: inv.append(f"V5 stall: max block interval {max(iv):.1f}s > 10s")
    unver = sum(1 for r in rows if r["verification_status"] != "verified")
    if unver > 2: inv.append(f"V1 {unver} heights lack RPC verification")
    elif unver: warn.append(f"{unver} tail row(s) not RPC-verified")
    dup = sum(int(r["num_duplicate_txs"]) for r in rows if r.get("num_duplicate_txs") not in ("", None))
    if dup: warn.append(f"{dup} duplicate committed transactions")
    comm = sum(int(r["num_unique_txs"]) for r in rows if r.get("num_unique_txs") not in ("", None))
tm = load("raw/traffic_manifest.json")
if tm:
    s = tm["stats"]; exp = sum((b - a) * t for a, b, t in tm["phases"])
    if s["skipped_max_in_flight"] > 0: inv.append(f"V4 {s['skipped_max_in_flight']} client-side skips (max-in-flight bound hit)")
    bad = s["http_other"] + s["errors"]
    if s["attempted"] and bad / s["attempted"] > 0.01: inv.append(f"V4 HTTP failure rate {bad/s['attempted']:.3%} > 1%")

    # Legacy manifests have neither field and retain the historical tolerance.
    # New manifests must provide both fields and account for every scheduled slot.
    has_missed = "missed_schedule_slots" in s
    has_scheduled = "scheduled_slots" in s
    if has_missed or has_scheduled:
        if not (has_missed and has_scheduled):
            inv.append("V4 incomplete slot-accounting fields")
        else:
            missed = s["missed_schedule_slots"]
            recorded_scheduled = s["scheduled_slots"]
            try:
                missed_int = int(missed)
                scheduled_int = int(recorded_scheduled)
                if missed_int < 0 or missed_int != missed:
                    raise ValueError
                if scheduled_int < 0 or scheduled_int != recorded_scheduled:
                    raise ValueError
                if abs(recorded_scheduled - exp) > 1e-9:
                    inv.append(f"V4 scheduled_slots {recorded_scheduled} != phase schedule {exp:.0f}")
                if s["attempted"] + missed_int != scheduled_int:
                    inv.append(
                        f"V4 slot accounting mismatch: attempted {s['attempted']} + "
                        f"missed {missed_int} != scheduled {scheduled_int}"
                    )
                if missed_int > 0:
                    inv.append(f"V4 {missed_int} scheduled slot(s) missed")
            except (TypeError, ValueError, OverflowError):
                inv.append("V4 invalid slot-accounting counts")
    elif abs(s["attempted"] - exp) > 2:
        inv.append(f"V4 attempted {s['attempted']} != scheduled {exp:.0f}")

    if rows and s["http_200"] and comm < 0.95 * s["http_200"]: warn.append(f"committed unique {comm} < 95% of accepted {s['http_200']}")
else: inv.append("V4 traffic_manifest.json missing")
fault_actual = None
if man["fault_percentage"]:
    lines = open(os.path.join(run, "logs/chaos_events.log")).read().splitlines() if os.path.exists(os.path.join(run, "logs/chaos_events.log")) else []
    idx = max([i for i, l in enumerate(lines) if " SCHEDULE " in l], default=None)   # ignore selftest/preflight lines before the scheduled window
    ev = lines[idx + 1:] if idx is not None else []
    if idx is None: inv.append("V3 no SCHEDULE record in chaos_events.log (fault window not evidenced)")
    applied = [(re.search(r"validator=(\d+)", l).group(1), float(re.search(r"epoch=([\d.]+)", l).group(1))) for l in ev if "FAULT_APPLIED" in l]
    removed = [(re.search(r"validator=(\d+)", l).group(1), float(re.search(r"epoch=([\d.]+)", l).group(1)), int(re.search(r"rules_removed=(\d+)", l).group(1)), int(re.search(r"dropped_pkts_while_active=(\d+)", l).group(1))) for l in ev if "FAULT_REMOVED" in l and "rules_removed=" in l]
    sch_removed = [r for r in removed if r[2] >= 2]
    t0 = man.get("schedule_t0_epoch")
    if sorted({v for v, _ in applied}) != ["5", "6"]: inv.append(f"V3 fault applied to validators {sorted({v for v, _ in applied})}, expected ['5','6']")
    if len({r[0] for r in sch_removed}) < 2: inv.append("V3 fault removal (2 rules each) not evidenced for both validators")
    if applied and sch_removed and t0:
        a0, r0 = min(e for _, e in applied), max(e for _, e, _, _ in sch_removed)
        fault_actual = {"applied_epoch": a0, "removed_epoch": r0, "offset_start_s": a0 - t0, "offset_end_s": r0 - t0}
        # New-format chaos logs carry monotonic offsets (mono_rel_t0_s). CLOCK_REALTIME on the WSL2 testbed
        # steps relative to CLOCK_MONOTONIC, so wall `epoch=` stamps can drift from the plan by the accumulated
        # step even when the fault ran on schedule. When monotonic offsets exist they are the basis for this
        # check (tolerance UNCHANGED); legacy logs keep the wall-clock check below exactly as before.
        def _rel(tag):
            return [float(m.group(1)) for l in ev if tag in l for m in [re.search(r"mono_rel_t0_s=(-?[\d.]+)", l)] if m]
        rel_a, rel_r = _rel("TIMING apply_done"), _rel("TIMING remove_done")
        if rel_a and rel_r:
            a_off, r_off = min(rel_a), max(rel_r)
            fault_actual.update({"offset_start_mono_s": a_off, "offset_end_mono_s": r_off, "timing_basis": "monotonic"})
            if abs(a_off - man["fault_start_s"]) > 3 or abs(r_off - man["fault_end_s"]) > 3:
                inv.append(f"V3 fault timing off schedule (monotonic clock): applied at T0+{a_off:.1f}s (planned {man['fault_start_s']}), removed at T0+{r_off:.1f}s (planned {man['fault_end_s']})")
        elif abs((a0 - t0) - man["fault_start_s"]) > 3 or abs((r0 - t0) - man["fault_end_s"]) > 3:
            inv.append(f"V3 fault timing off schedule: applied at T0+{a0 - t0:.1f}s (planned {man['fault_start_s']}), removed at T0+{r0 - t0:.1f}s (planned {man['fault_end_s']})")
    fin = open(os.path.join(run, "logs/chaos_final_status.txt")).read() if os.path.exists(os.path.join(run, "logs/chaos_final_status.txt")) else ""
    if "ACTIVE" in fin or "clean" not in fin: inv.append("V3 final chaos state not clean")
    for v in ("5", "6"):
        if sch_removed and sum(r[3] for r in sch_removed if r[0] == v) == 0: inv.append(f"V3 no packets were dropped on validator {v} while the fault was active (that validator was not observably impaired)")
mp = os.path.join(run, "raw/mempool_samples.csv")
if os.path.exists(mp):
    M = [int(r["mempool_txs"]) for r in csv.DictReader(open(mp)) if r["ok"] == "1" and r["mempool_txs"] != ""]
    cap = man.get("mempool_capacity_txs", 5000)
    try:
        cap = int(cap)
        if cap <= 0:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        cap = 5000
        warn.append("invalid mempool_capacity_txs in manifest; using legacy fallback 5000")
    if M and max(M) >= 0.5 * cap:
        warn.append(f"mempool peak {max(M)} >= 50% of {cap} cap")
out = {"criteria_version": 1, "valid": not inv, "invalid_reasons": inv, "warnings": warn, "fault_actual": fault_actual, "run_class": man["run_class"], "mode": man["mode"]}
print(json.dumps(out, indent=2)); sys.exit(0 if not inv else 1)
