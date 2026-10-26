#!/usr/bin/env python3
"""verify_tier1.py - independent, RPC-based proof of decision-at-H -> effective-at-H+1.

NOTHING here trusts the application's own bookkeeping for the PASS decision:
effective Synchrony comes from CometBFT's `/consensus_params?height=N` on EVERY
validator; the only thing read from the app is the telemetry event, which is
cross-checked against CometBFT's own `block_results.consensus_param_updates`.

Algorithm (every height in range is checked; nothing is skipped, there is no
check limit):
  start = max(1, from_height-1)   # so an update decided at from_height-1 is accounted for
  prev  = rpc_effective(start) on validator 0   (anchor; for from_height==1 it is genesis)
  for H in start..top:
      every validator must report consensus_params(H) == expected(H)   [continuity]
      if block_results(H).consensus_param_updates has synchrony:
          expected(H+1) = returned value, else expected(H+1) = expected(H)
          consensus_params(H) must still be the PREVIOUS value (not effective at H)
          consensus_params(H+1) must equal the returned value on ALL validators
      telemetry update_decided must equal (consensus_param_updates is not None)
Exit 0 only if every check passed (and, unless --expect-none, >= --min-decisions
decisions were found). Any RPC error is a FAIL with the reason recorded.
"""
import argparse, csv, json, sys, time, urllib.request

DEFAULT_HOSTS = ",".join(f"http://127.0.0.1:{26657+i}" for i in range(7))


class RpcError(Exception):
    pass


def rpc(host, path, timeout=15):
    try:
        with urllib.request.urlopen(f"{host}{path}", timeout=timeout) as r:
            d = json.load(r)
    except Exception as e:  # network/HTTP/JSON
        raise RpcError(f"{host}{path}: {type(e).__name__}: {e}")
    if d.get("error"):
        raise RpcError(f"{host}{path}: {d['error']}")
    return d["result"]


def norm_host(h):
    h = h.strip()
    return h if h.startswith(("http://", "https://")) else "http://" + h


def sync_at(host, h):
    p = rpc(host, f"/consensus_params?height={h}")["consensus_params"].get("synchrony")
    if not p:
        raise RpcError(f"{host}: no synchrony params at height {h} (PBTS/Synchrony not available)")
    return int(p["message_delay"]), int(p["precision"])


def event_attrs(block_results):
    for e in block_results.get("finalize_block_events") or []:
        if e["type"] == "entropychain":
            return {a["key"]: a["value"] for a in e["attributes"]}
    return None


def verify(hosts, from_height=1, to_height=0, min_decisions=1, expect_none=False, progress=False):
    rep = {"tool": "verify_tier1.py", "hosts": hosts, "failures": [], "decisions": [], "per_height": []}
    fail = lambda msg, **kw: rep["failures"].append({"reason": msg, **kw})
    try:
        st = [rpc(h, "/status") for h in hosts]
    except RpcError as e:
        fail(f"cannot reach every validator: {e}")
        rep["result"] = "FAIL"
        return rep
    rep["chain_ids"] = sorted({s["node_info"]["network"] for s in st})
    rep["cometbft_version"] = sorted({s["node_info"]["version"] for s in st})
    rep["catching_up"] = [s["sync_info"]["catching_up"] for s in st]
    rep["latest_heights"] = [int(s["sync_info"]["latest_block_height"]) for s in st]
    if len(rep["chain_ids"]) != 1:
        fail("validators disagree on chain id", chain_ids=rep["chain_ids"])
    if any(rep["catching_up"]):
        fail("a validator is still catching up", catching_up=rep["catching_up"])
    top = to_height or (min(rep["latest_heights"]) - 1)  # H+1 must exist on every node
    start = max(1, from_height - 1)
    rep["verified_range"] = [start, top]
    rep["requested_from_height"] = from_height
    if top < start:
        fail("empty verification range", start=start, top=top)
        rep["result"] = "FAIL"
        return rep
    rep["anchor"] = "genesis-state (height 1)" if start == 1 else f"RPC-effective state at height {start} (decisions before it are not re-verified)"
    try:
        expected = sync_at(hosts[0], start)
    except RpcError as e:
        fail(f"cannot read anchor state: {e}")
        rep["result"] = "FAIL"
        return rep
    n_updates = 0
    for H in range(start, top + 1):
        try:
            per = [sync_at(h, H) for h in hosts]
            br = rpc(hosts[0], f"/block_results?height={H}")
            cpu = br.get("consensus_param_updates")
            ev = event_attrs(br)
            decided_telemetry = (ev or {}).get("update_decided") == "true"
            has_update = bool(cpu and cpu.get("synchrony"))
        except RpcError as e:
            fail(f"RPC failure at height {H}: {e}", height=H)
            continue
        if cpu and not cpu.get("synchrony"):
            fail("consensus_param_updates present but without synchrony", height=H)
        if ev is not None and decided_telemetry != has_update:
            fail("telemetry update_decided disagrees with CometBFT consensus_param_updates", height=H,
                 telemetry=decided_telemetry, consensus_param_updates=has_update)
        agree = len(set(per)) == 1
        if not agree:
            fail("validators disagree on effective Synchrony", height=H, values={h: list(v) for h, v in zip(hosts, per)})
        if per[0] != expected:
            fail("effective Synchrony deviates from expected continuity", height=H, rpc=list(per[0]), expected=list(expected))
        row = {"height": H, "rpc_effective_message_delay_ns": per[0][0], "rpc_effective_precision_ns": per[0][1],
               "all_validators_agree": agree, "update_returned": has_update}
        if has_update:
            n_updates += 1
            new = (int(cpu["synchrony"]["message_delay"]), int(cpu["synchrony"]["precision"]))
            try:
                nxt = [sync_at(h, H + 1) for h in hosts]
            except RpcError as e:
                fail(f"cannot read H+1 for decision at {H}: {e}", height=H)
                continue
            d = {"decision_height": H, "returned_ns": list(new), "previous_effective_ns": list(expected),
                 "effective_at_H_ns": sorted({tuple(x) for x in per}),
                 "effective_at_H_plus_1_ns": sorted({tuple(x) for x in nxt}),
                 "H_still_previous": set(per) == {expected},
                 "H_plus_1_equals_returned": set(nxt) == {new},
                 "all_validators_agree_at_H_plus_1": len(set(nxt)) == 1,
                 "per_validator_at_H_plus_1": {h: list(v) for h, v in zip(hosts, nxt)}}
            d["effective_at_H_ns"] = [list(x) for x in d["effective_at_H_ns"]]
            d["effective_at_H_plus_1_ns"] = [list(x) for x in d["effective_at_H_plus_1_ns"]]
            d["pass"] = d["H_still_previous"] and d["H_plus_1_equals_returned"] and d["all_validators_agree_at_H_plus_1"]
            if not d["pass"]:
                fail("H -> H+1 semantics violated", height=H, detail={k: d[k] for k in ("H_still_previous", "H_plus_1_equals_returned", "all_validators_agree_at_H_plus_1")})
            rep["decisions"].append(d)
            expected = new
            row["decision_returned_ns"] = list(new)
        rep["per_height"].append(row)
        if progress and H % 50 == 0:
            print(f"  verified through height {H}", file=sys.stderr)
    rep["updates_seen_total"] = n_updates
    rep["decisions_checked"] = len(rep["decisions"])
    rep["decisions_passed"] = sum(1 for d in rep["decisions"] if d["pass"])
    if rep["decisions_checked"] != n_updates:
        fail("internal: not every update was checked", seen=n_updates, checked=rep["decisions_checked"])
    if expect_none:
        rep["baseline_no_updates"] = n_updates == 0
        if n_updates:
            fail(f"baseline mode expected zero Synchrony updates, saw {n_updates}")
    elif n_updates < min_decisions:
        fail(f"only {n_updates} decisions found, need >= {min_decisions}")
    rep["result"] = "PASS" if not rep["failures"] else "FAIL"
    rep["generated_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hosts", default=DEFAULT_HOSTS)
    ap.add_argument("--from-height", type=int, default=1)
    ap.add_argument("--to-height", type=int, default=0)
    ap.add_argument("--min-decisions", type=int, default=1)
    ap.add_argument("--expect-none", action="store_true", help="fixed baseline: require ZERO updates")
    ap.add_argument("--report", default="", help="write full JSON report here")
    ap.add_argument("--csv-out", default="", help="write per-height RPC-verified effective Synchrony CSV here")
    a = ap.parse_args(argv)
    hosts = [norm_host(h) for h in a.hosts.split(",") if h.strip()]
    rep = verify(hosts, a.from_height, a.to_height, a.min_decisions, a.expect_none, progress=True)
    if a.report:
        with open(a.report, "w") as f:
            json.dump(rep, f, indent=2)
    if a.csv_out and rep["per_height"]:
        with open(a.csv_out, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["height", "rpc_effective_message_delay_ns", "rpc_effective_precision_ns", "all_validators_agree", "update_returned", "decision_returned_ns"])
            w.writeheader()
            for r in rep["per_height"]:
                r = dict(r); r["decision_returned_ns"] = json.dumps(r.get("decision_returned_ns", ""))
                w.writerow(r)
    summ = {k: rep.get(k) for k in ("result", "verified_range", "updates_seen_total", "decisions_checked", "decisions_passed", "chain_ids")}
    summ["failure_count"] = len(rep["failures"])
    if rep["failures"]:
        summ["first_failure"] = rep["failures"][0]
    print(json.dumps(summ))
    return 0 if rep["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
