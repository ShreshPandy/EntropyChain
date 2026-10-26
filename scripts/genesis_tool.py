#!/usr/bin/env python3
"""genesis_tool.py - shared testnet assembly/validation for the Docker AND native testbeds.

  genesis_tool.py assemble --root DIR --style docker|native [--set section.key=value ...]
  genesis_tool.py validate --root DIR

Expects DIR/node0..node{N-1}/ each produced by `cometbft init` (keys present).
Writes ONE identical genesis (equal power, canonical initial Synchrony, PBTS and
vote extensions enabled from height 1, deprecated `abci` params removed) into every
node and patches each config.toml (moniker, listen addresses, persistent peers).
All constants come from experiments/canonical.env.
"""
import argparse, base64, datetime, hashlib, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load_env(path=None):
    path = path or os.path.join(HERE, "..", "experiments", "canonical.env")
    env = {}
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k] = v.strip().strip('"')
    return env


def node_id(home):
    nk = json.load(open(f"{home}/config/node_key.json"))
    raw = base64.b64decode(nk["priv_key"]["value"])
    pub = raw[32:]
    return hashlib.sha256(pub).hexdigest()[:40]


def set_toml(text, section, key, value):
    out, cur, done = [], "", False
    for line in text.split("\n"):
        m = re.match(r"^\[(.+)\]\s*$", line)
        if m:
            cur = m.group(1)
        if not done and cur == section and re.match(rf"^{re.escape(key)}\s*=", line):
            line, done = f"{key} = {value}", True
        out.append(line)
    if not done:
        raise SystemExit(f"config key [{section}] {key} not found in config.toml")
    return "\n".join(out)


def assemble(a):
    env = load_env()
    n = int(env["NUM_VALIDATORS"])
    md_ns = int(env["INITIAL_MESSAGE_DELAY_MS"]) * 10**6
    pr_ns = int(env["INITIAL_PRECISION_MS"]) * 10**6
    homes = [f"{a.root}/node{i}" for i in range(n)]
    ids = [node_id(h) for h in homes]
    vals = []
    for i, h in enumerate(homes):
        pv = json.load(open(f"{h}/config/priv_validator_key.json"))
        vals.append({"name": f"validator-{i}", "power": env["VALIDATOR_POWER"], "address": pv["address"], "pub_key": pv["pub_key"]})
    g = json.load(open(f"{homes[0]}/config/genesis.json"))
    g["chain_id"] = env["CHAIN_ID"]
    g["genesis_time"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000000Z")
    g["validators"] = vals
    cp = g["consensus_params"]
    cp.pop("abci", None)
    cp["feature"] = {"vote_extensions_enable_height": "1", "pbts_enable_height": "1"}
    cp["synchrony"] = {"message_delay": str(md_ns), "precision": str(pr_ns)}
    sets = [s.split("=", 1) for s in (a.set or [])]
    for i, h in enumerate(homes):
        json.dump(g, open(f"{h}/config/genesis.json", "w"), indent=2)
        p = f"{h}/config/config.toml"
        s = open(p, encoding="utf-8").read()
        s = set_toml(s, "", "moniker", f'"validator-{i}"')
        if a.style == "docker":
            prefix = os.environ.get("NET_PREFIX", "entropychain-validator")
            peers = ",".join(f"{ids[j]}@{prefix}-{j}:26656" for j in range(n) if j != i)
            s = set_toml(s, "rpc", "laddr", '"tcp://0.0.0.0:26657"')
            s = set_toml(s, "p2p", "laddr", '"tcp://0.0.0.0:26656"')
            s = set_toml(s, "p2p", "external_address", f'"tcp://{prefix}-{i}:26656"')
        else:
            peers = ",".join(f"{ids[j]}@127.0.0.1:{26756+j}" for j in range(n) if j != i)
            s = set_toml(s, "rpc", "laddr", f'"tcp://127.0.0.1:{26657+i}"')
            s = set_toml(s, "p2p", "laddr", f'"tcp://127.0.0.1:{26756+i}"')
        s = set_toml(s, "p2p", "persistent_peers", f'"{peers}"')
        s = set_toml(s, "p2p", "addr_book_strict", "false")
        s = set_toml(s, "p2p", "allow_duplicate_ip", "true")
        s = set_toml(s, "rpc", "pprof_laddr", '""') if False else s
        for k, v in sets:
            sec, key = k.rsplit(".", 1)
            s = set_toml(s, sec, key, v)
        open(p, "w", encoding="utf-8").write(s)
    print(f"assembled {n} nodes style={a.style} chain_id={env['CHAIN_ID']} synchrony={md_ns}/{pr_ns}ns")
    return validate(a)


def validate(a):
    env = load_env()
    n = int(env["NUM_VALIDATORS"])
    errs, hashes = [], set()
    gs = []
    for i in range(n):
        p = f"{a.root}/node{i}/config/genesis.json"
        raw = open(p, "rb").read()
        hashes.add(hashlib.sha256(raw).hexdigest())
        gs.append(json.loads(raw))
    if len(hashes) != 1:
        errs.append(f"genesis files differ across nodes ({len(hashes)} distinct)")
    g = gs[0]
    cp = g["consensus_params"]
    if g["chain_id"] != env["CHAIN_ID"]: errs.append("chain id mismatch")
    if len(g["validators"]) != n: errs.append("wrong validator count")
    if {v["power"] for v in g["validators"]} != {env["VALIDATOR_POWER"]}: errs.append("validator powers not all equal to canonical")
    if len({v["address"] for v in g["validators"]}) != n: errs.append("duplicate validator address")
    if "abci" in cp: errs.append("deprecated consensus_params.abci present")
    f = cp.get("feature", {})
    if f.get("vote_extensions_enable_height") != "1": errs.append("vote extensions not enabled at height 1")
    if f.get("pbts_enable_height") != "1": errs.append("PBTS not enabled at height 1")
    sy = cp.get("synchrony", {})
    if sy.get("message_delay") != str(int(env["INITIAL_MESSAGE_DELAY_MS"]) * 10**6) or sy.get("precision") != str(int(env["INITIAL_PRECISION_MS"]) * 10**6):
        errs.append(f"synchrony {sy} != canonical {env['INITIAL_MESSAGE_DELAY_MS']}ms/{env['INITIAL_PRECISION_MS']}ms")
    for i in range(n):
        pv = json.load(open(f"{a.root}/node{i}/config/priv_validator_key.json"))
        if pv["address"] != g["validators"][i]["address"]: errs.append(f"node{i} key does not match genesis validator {i}")
    gh = hashes.pop() if len(hashes) == 1 else "MISMATCH"
    print(json.dumps({"genesis_sha256": gh, "validators": n, "errors": errs}))
    return 1 if errs else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("assemble"); s.add_argument("--root", required=True); s.add_argument("--style", choices=["docker", "native"], required=True); s.add_argument("--set", action="append")
    v = sub.add_parser("validate"); v.add_argument("--root", required=True)
    a = ap.parse_args()
    sys.exit(assemble(a) if a.cmd == "assemble" else validate(a))
