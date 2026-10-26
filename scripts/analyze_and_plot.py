#!/usr/bin/env python3
"""analyze_and_plot.py - collect per-height data from CometBFT RPC, merge the independent
RPC verification, summarise, and plot.

  collect  --rpc URL --label L --t0-epoch E --out CSV [--verification-csv V.csv] [--start-height N --end-height M]
  summary  --csv LABEL=PATH ... [--traffic LABEL=PATH] [--mempool LABEL=PATH] --out summary.json
  compare  --csv LABEL=PATH ... --outdir DIR

Column semantics (never mixed):
  target_message_delay_ms / target_precision_ms ........ what the controller computed at this height
  update_decided / decision_height / effective_from_height  FinalizeBlock(H) RETURNED a ConsensusParamUpdates; effective from H+1
  app_bookkeeping_effective_*_ms ......................... the APPLICATION'S OWN belief (telemetry event; NOT proof)
  rpc_verified_effective_*_ms ............................ CometBFT /consensus_params?height=H on every validator
                                                          (from verify_tier1.py --csv-out); blank if not verified
  verification_status .................................... verified | app_rpc_mismatch | unverified
Telemetry latency fields are authenticated validator SELF-REPORTS (median over reporting validators),
not proofs of physical network latency.
"""
import argparse, csv, json, math, os, sys, urllib.request
from datetime import datetime, timezone

NUMERIC = lambda s: isinstance(s, str) and s.lstrip("-").replace(".", "", 1).isdigit()
EVENT_MAP = {  # event attribute -> CSV column
    "controller_mode": "controller_mode", "hv": "hv", "hvote_conf": "hvote_conf", "hl": "hl", "hr": "hr",
    "rho_vote": "rho_vote", "num_latency_samples": "num_latency_samples", "obs_latency_samples": "obs_latency_samples",
    "median_latency_ms": "self_reported_median_latency_ms", "agg_valid": "agg_valid",
    "alpha": "alpha", "beta": "beta", "gamma": "gamma", "delta": "delta", "hc": "hc", "hs": "hs", "dhcdt": "dhcdt",
    "raw_state": "raw_state", "reported_state": "state", "hysteresis_up": "hysteresis_up", "hysteresis_down": "hysteresis_down",
    "dwell_counter": "dwell_counter", "dwell_required": "dwell_required", "transition_target": "transition_target",
    "target_message_delay_ms": "target_message_delay_ms", "target_precision_ms": "target_precision_ms",
    "effective_message_delay_ms": "app_bookkeeping_effective_message_delay_ms",
    "effective_precision_ms": "app_bookkeeping_effective_precision_ms",
    "previous_effective_message_delay_ms": "previous_app_effective_message_delay_ms",
    "previous_effective_precision_ms": "previous_app_effective_precision_ms",
    "update_decided": "update_decided", "decision_height": "decision_height", "effective_from_height": "effective_from_height",
    "returned_message_delay_ms": "returned_message_delay_ms", "returned_precision_ms": "returned_precision_ms",
}
COLS = ["height", "time_utc", "seconds_since_start", "num_txs", "num_unique_txs", "num_duplicate_txs", "interval_s", "realized_tps", "round_used", "prev_block_commit_round"] + \
       list(dict.fromkeys(EVENT_MAP.values())) + ["rpc_verified_effective_message_delay_ms", "rpc_verified_effective_precision_ms", "all_validators_agree", "verification_status"]


def rpc_get(base, path, timeout=15):
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=timeout) as r:
        d = json.load(r)
    if d.get("error"):
        raise RuntimeError(f"{base}{path}: {d['error']}")
    return d["result"]


def decode_attr(v):
    """Numeric-first: plain numeric strings (e.g. '2726') are valid base64 and must NOT be decoded."""
    if v is None or NUMERIC(v) or v in ("true", "false"):
        return v
    import base64, binascii
    try:
        raw = base64.b64decode(v, validate=True)
        s = raw.decode("utf-8")
        if s.isprintable() and len(v) % 4 == 0 and len(v) >= 8 and not v.isalpha():
            return s
    except (binascii.Error, UnicodeDecodeError, ValueError):
        pass
    return v


def event_dict(br):
    for e in br.get("finalize_block_events") or []:
        if e["type"] == "entropychain":
            return {decode_attr(a["key"]) if not a["key"].isidentifier() else a["key"]: decode_attr(a["value"]) for a in e["attributes"]}
    return {}


def parse_time(s):
    s = s.rstrip("Z")
    if "." in s:
        a, b = s.split(".")
        s = f"{a}.{b[:6]}"
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def load_verification(path):
    out = {}
    if path and os.path.exists(path):
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                out[int(r["height"])] = r
    return out



def build_tx_audit_rows(height, decoded_txs, hashes, first_seen_location):
    """Build per-transaction audit rows and track the first observed location."""
    rows = []
    for tx_index, (raw, tx_hash) in enumerate(zip(decoded_txs, hashes), start=1):
        first = first_seen_location.get(tx_hash)
        seed, nonce_value = "", ""
        parts = raw.split(b":", 3)
        if len(parts) == 4 and parts[0] == b"ec":
            try:
                seed = parts[1].decode("ascii")
                nonce_value = parts[2].decode("ascii")
            except UnicodeDecodeError:
                pass

        rows.append({
            "block_height": height,
            "ordinary_tx_index": tx_index,
            "sha256": tx_hash,
            "decoded_seed": seed,
            "decoded_nonce": nonce_value,
            "seen_before": int(first is not None),
            "same_block_duplicate": int(first is not None and first[0] == height),
            "first_seen_height": first[0] if first else "",
            "first_seen_tx_index": first[1] if first else "",
        })
        first_seen_location.setdefault(tx_hash, (height, tx_index))
    return rows


def cmd_collect(a):
    base = a.rpc
    top = a.end_height or int(rpc_get(base, "/status")["sync_info"]["latest_block_height"]) - 1
    ver = load_verification(a.verification_csv)
    rows, prev_t = [], None
    blocks = {}
    import hashlib, base64
    seen = set()
    tx_audit_rows = []
    first_seen_location = {}
    for h in range(max(1, a.start_height - 1), top + 2):
        blocks[h] = rpc_get(base, f"/block?height={h}")["block"]
    for h in range(a.start_height, top + 1):
        b = blocks[h]; t = parse_time(b["header"]["time"])
        pt = parse_time(blocks[h - 1]["header"]["time"]) if h - 1 in blocks else None
        interval = (t - pt).total_seconds() if pt else None
        txs = (b["data"]["txs"] or [])[1:]  # drop the aggregation tx (txs[0])
        ntx = len(txs)
        decoded_txs = [base64.b64decode(x) for x in txs]
        hashes = [hashlib.sha256(raw).hexdigest() for raw in decoded_txs]
        dup = sum(1 for x in hashes if x in seen)  # repeats from earlier blocks
        if getattr(a, "tx_audit_out", ""):
            tx_audit_rows.extend(
                build_tx_audit_rows(h, decoded_txs, hashes, first_seen_location)
            )
        seen.update(hashes)
        row = {c: "" for c in COLS}
        row.update(height=h, time_utc=t.isoformat(), seconds_since_start=f"{t.timestamp() - a.t0_epoch:.3f}", num_txs=ntx, num_unique_txs=ntx - dup, num_duplicate_txs=dup,
                   interval_s=f"{interval:.4f}" if interval else "", realized_tps=f"{ntx / interval:.3f}" if interval else "",
                   round_used=(blocks[h + 1]["last_commit"]["round"] if h + 1 in blocks else ""),
                   prev_block_commit_round=b["last_commit"]["round"])
        ev = event_dict(rpc_get(base, f"/block_results?height={h}"))
        for k, col in EVENT_MAP.items():
            if k in ev:
                row[col] = ev[k]
        v = ver.get(h)
        if v:
            md, pr = int(v["rpc_effective_message_delay_ns"]) // 10**6, int(v["rpc_effective_precision_ns"]) // 10**6
            row.update(rpc_verified_effective_message_delay_ms=md, rpc_verified_effective_precision_ms=pr, all_validators_agree=v["all_validators_agree"])
            same = str(md) == str(row["app_bookkeeping_effective_message_delay_ms"]) and str(pr) == str(row["app_bookkeeping_effective_precision_ms"])
            row["verification_status"] = "verified" if (same and v["all_validators_agree"] == "True") else "app_rpc_mismatch"
        else:
            row["verification_status"] = "unverified"
        rows.append(row)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS); w.writeheader(); w.writerows(rows)
    if getattr(a, "tx_audit_out", ""):
        audit_path = a.tx_audit_out
        os.makedirs(os.path.dirname(audit_path) or ".", exist_ok=True)
        audit_fields = [
            "block_height", "ordinary_tx_index", "sha256",
            "decoded_seed", "decoded_nonce", "seen_before", "same_block_duplicate",
            "first_seen_height", "first_seen_tx_index",
        ]
        with open(audit_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=audit_fields)
            w.writeheader()
            w.writerows(tx_audit_rows)
        print(json.dumps({"tx_audit_out": audit_path, "tx_audit_rows": len(tx_audit_rows)}))
    st = {}
    for r in rows: st[r["verification_status"]] = st.get(r["verification_status"], 0) + 1
    print(json.dumps({"label": a.label, "rows": len(rows), "out": a.out, "verification_status_counts": st}))


def fnum(x):
    try: return float(x)
    except (TypeError, ValueError): return None


def load_csv(p):
    return list(csv.DictReader(open(p)))


def pct(vals, q):
    v = sorted(vals)
    return v[min(len(v) - 1, int(q * (len(v) - 1) + 0.5))] if v else None


def summarize(label, rows, traffic=None, mempool=None, fault=None):
    iv = [fnum(r["interval_s"]) for r in rows if fnum(r["interval_s"])]
    tps = [fnum(r["realized_tps"]) for r in rows if fnum(r["realized_tps"]) is not None]
    rounds = [int(float(r["round_used"])) for r in rows if r["round_used"] != ""]
    committed = sum(int(r["num_txs"]) for r in rows if r["num_txs"] != "")
    span = (fnum(rows[-1]["seconds_since_start"]) - fnum(rows[0]["seconds_since_start"])) if len(rows) > 1 else None
    dec = [r for r in rows if r["update_decided"] == "true"]
    mags = []
    for r in dec:
        a, b = fnum(r["returned_message_delay_ms"]), fnum(r["previous_app_effective_message_delay_ms"])
        if a is not None and b is not None: mags.append(abs(a - b))
    ver = {}
    for r in rows: ver[r["verification_status"]] = ver.get(r["verification_status"], 0) + 1
    sc = {}
    for r in rows: sc[r["state"]] = sc.get(r["state"], 0) + 1
    s = {"label": label, "blocks": len(rows), "committed_user_txs": committed, "window_s": span,
         "mean_realized_tps_over_window": committed / span if span else None,
         "mean_block_interval_s": sum(iv) / len(iv) if iv else None, "p95_block_interval_s": pct(iv, 0.95), "max_block_interval_s": max(iv) if iv else None,
         "stalls_gt_10s": sum(1 for x in iv if x > 10),
         "round_change_rate_FR": sum(1 for x in rounds if x > 0) / len(rounds) if rounds else None,
         "block_success_rate_SR_pct": 100.0 * sum(1 for x in rounds if x == 0) / len(rounds) if rounds else None,
         "mean_hc": _mean(rows, "hc"), "mean_hs": _mean(rows, "hs"), "entropy_stability_SH": (1 - _mean(rows, "hs")) if _mean(rows, "hs") is not None else None,
         "mean_rho_vote": _mean(rows, "rho_vote"),
         "synchrony_updates_decided": len(dec), "mean_update_magnitude_message_delay_ms": sum(mags) / len(mags) if mags else None,
         "state_block_counts": sc, "verification_status_counts": ver,
         "final_target_message_delay_ms": rows[-1]["target_message_delay_ms"], "final_rpc_effective_message_delay_ms": rows[-1]["rpc_verified_effective_message_delay_ms"]}
    if traffic:
        T = load_csv(traffic)
        s["workload"] = {"attempts": len(T), "http_200": sum(1 for r in T if r["http_status"] == "200"),
                         "http_failures": sum(1 for r in T if r["http_status"] not in ("200", "-2")),
                         "client_skipped_max_in_flight": sum(1 for r in T if r["http_status"] == "-2"),
                         "mean_request_latency_s": _mean(T, "request_latency_s")}
    if mempool:
        M = [r for r in load_csv(mempool) if r["ok"] == "1" and r["mempool_txs"] != ""]
        mx = max((int(r["mempool_txs"]) for r in M), default=None)
        s["mempool"] = {"max_txs_any_validator": mx, "samples": len(M)}
    return s


def _mean(rows, k):
    v = [fnum(r[k]) for r in rows if fnum(r.get(k)) is not None]
    return sum(v) / len(v) if v else None


def kv(items):
    return [(i.split("=", 1)[0], i.split("=", 1)[1]) for i in items or []]


def cmd_summary(a):
    traffic, mem = dict(kv(a.traffic)), dict(kv(a.mempool))
    out = [summarize(l, load_csv(p), traffic.get(l), mem.get(l)) for l, p in kv(a.csv)]
    # relative metrics vs the first label (baseline) - computed only from measured values
    base = out[0]
    for s in out[1:]:
        rel = {}
        def imp(name, key, lower_better):
            b, x = base.get(key), s.get(key)
            if b not in (None, 0) and x is not None:
                rel[name] = 100.0 * ((b - x) / b if lower_better else (x - b) / b)
        imp("latency_proxy_improvement_IL_pct(mean_block_interval)", "mean_block_interval_s", True)
        imp("TPS_improvement_ITPS_pct", "mean_realized_tps_over_window", False)
        imp("round_improvement_IR_pct", "round_change_rate_FR", True)
        imp("entropy_reduction_ER_pct(mean_hs)", "mean_hs", True)
        s["relative_to_" + base["label"]] = rel
    json.dump(out, open(a.out, "w"), indent=2)
    print(json.dumps([{k: s[k] for k in ("label", "blocks", "mean_realized_tps_over_window", "mean_block_interval_s", "round_change_rate_FR", "synchrony_updates_decided")} for s in out], indent=1))


def cmd_compare(a):
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    os.makedirs(a.outdir, exist_ok=True)
    data = [(l, load_csv(p)) for l, p in kv(a.csv)]
    X = lambda rows: [fnum(r["seconds_since_start"]) for r in rows]
    Y = lambda rows, k: [fnum(r[k]) for r in rows]
    shade = lambda ax: [ax.axvspan(*a.fault_window, color="red", alpha=0.08, label="fault window (P2P packet loss)")] if a.fault_window else None
    def fig(name, fn, title, ylabel):
        f, ax = plt.subplots(figsize=(9, 4)); shade(ax); fn(ax); ax.set_title(title); ax.set_xlabel("seconds since schedule start"); ax.set_ylabel(ylabel); ax.legend(fontsize=7); f.tight_layout(); f.savefig(os.path.join(a.outdir, name), dpi=130); plt.close(f)
    def hc(ax):
        for l, r in data: ax.plot(X(r), Y(r, "hc"), alpha=0.35, label=f"{l} HC (raw)"); ax.plot(X(r), Y(r, "hs"), label=f"{l} Hs")
    fig("01_hc_hs.png", hc, "Composite entropy HC (raw) and smoothed Hs", "entropy")
    def wt(ax):
        for l, r in data:
            for k in ("alpha", "beta", "gamma", "delta"): ax.plot(X(r), Y(r, k), label=f"{l} {k}")
    fig("02_weights.png", wt, "Entropy component weights", "weight")
    fig("03_block_interval.png", lambda ax: [ax.plot(X(r), Y(r, "interval_s"), label=l) for l, r in data], "Block interval (consensus-latency proxy)", "seconds")
    def tp(ax):
        for l, r in data: ax.plot(X(r), Y(r, "realized_tps"), label=l, alpha=0.8)
    fig("04_tps.png", tp, "Realized on-chain TPS per block", "tx/s")
    fig("05_rounds.png", lambda ax: [ax.plot(X(r), Y(r, "round_used"), ".", label=l) for l, r in data], "Commit round per block", "round")
    def stt(ax):
        m = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
        for l, r in data: ax.step(X(r), [m.get(x["state"]) for x in r], where="post", label=f"{l} reported"); 
        ax.set_yticks(list(m.values())); ax.set_yticklabels(list(m.keys()))
    fig("06_states.png", stt, "Reported (hysteresis+dwell gated) state", "state")
    for fld, nm, num in (("message_delay", "MessageDelay", "07"), ("precision", "Precision", "08")):
        def sy(ax, fld=fld):
            for l, r in data:
                ax.plot(X(r), Y(r, f"target_{fld}_ms"), "--", alpha=0.6, label=f"{l} target (decided)")
                ax.step(X(r), Y(r, f"rpc_verified_effective_{fld}_ms"), where="post", label=f"{l} RPC-verified effective")
                ax.step(X(r), Y(r, f"app_bookkeeping_effective_{fld}_ms"), where="post", alpha=0.35, linestyle=":", label=f"{l} app bookkeeping (not proof)")
        fig(f"{num}_{fld}_target_vs_effective.png", sy, f"{nm}: target vs effective", "ms")
    def dh(ax):
        for l, r in data:
            d = [x for x in r if x["update_decided"] == "true"]
            ax.plot([fnum(x["seconds_since_start"]) for x in d], [int(x["decision_height"]) for x in d], "v", label=f"{l} decision at H")
            ax.plot([fnum(x["seconds_since_start"]) for x in d], [int(x["effective_from_height"]) for x in d], "^", label=f"{l} effective from H+1")
    fig("09_decision_vs_effective_height.png", dh, "Decision height H vs effective-from height H+1", "height")
    f, ax = plt.subplots(figsize=(7, 4)); S = [summarize(l, r) for l, r in data]
    ax.bar([s["label"] for s in S], [s["mean_block_interval_s"] or 0 for s in S]); ax.set_ylabel("mean block interval (s)"); ax.set_title("Arms compared (mean block interval)"); f.tight_layout(); f.savefig(os.path.join(a.outdir, "10_arm_comparison.png"), dpi=130); plt.close(f)
    print("figures written to", a.outdir)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect"); c.add_argument("--rpc", required=True); c.add_argument("--label", required=True)
    c.add_argument("--t0-epoch", type=float, required=True); c.add_argument("--start-height", type=int, default=2); c.add_argument("--end-height", type=int, default=None)
    c.add_argument("--verification-csv", default=""); c.add_argument("--out", required=True)
    c.add_argument("--tx-audit-out", default="", help="Optional per-transaction identity audit CSV")
    s = sub.add_parser("summary"); s.add_argument("--csv", action="append", required=True); s.add_argument("--traffic", action="append"); s.add_argument("--mempool", action="append"); s.add_argument("--out", required=True)
    m = sub.add_parser("compare"); m.add_argument("--csv", action="append", required=True); m.add_argument("--outdir", default="figures")
    m.add_argument("--fault-window", type=float, nargs=2, default=None)
    a = p.parse_args()
    {"collect": cmd_collect, "summary": cmd_summary, "compare": cmd_compare}[a.cmd](a)


if __name__ == "__main__":
    main()
