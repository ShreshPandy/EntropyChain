#!/usr/bin/env bash
# native_testnet.sh — 7 REAL CometBFT v1.0.1 validators as native processes on
# localhost (no Docker). Used where Docker is unavailable (CI / this audit
# sandbox). Same app binary, same genesis, same RPC/P2P port map as the
# Docker testbed (RPC 26657..26663, P2P 26756..26762).
#
#   scripts/native_testnet.sh gen              # fresh homes under $NT_DIR (backs up old)
#   scripts/native_testnet.sh start [MODE]     # MODE: fixed|adaptive_v1|adaptive_v3
#   scripts/native_testnet.sh stop [i]         # stop all, or one validator
#   scripts/native_testnet.sh startnode i MODE
#   scripts/native_testnet.sh status
set -euo pipefail
NT_DIR="${NT_DIR:-/tmp/ec-native}"
NODE="${EC_NODE_BIN:-/tmp/ec-node}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$ROOT/experiments/canonical.env"
N="$NUM_VALIDATORS"
# Optional identical config overrides for ALL arms, e.g. NT_SET="mempool.size=10000 mempool.max_txs_bytes=..."
EXTRA_SET=(); for kv in ${NT_SET:-}; do EXTRA_SET+=(--set "$kv"); done

gen() {
  if [ -d "$NT_DIR" ]; then mv "$NT_DIR" "${NT_DIR}.bak.$(date -u +%Y%m%dT%H%M%SZ)"; fi
  mkdir -p "$NT_DIR"
  for i in $(seq 0 $((N-1))); do "$NODE" -init-home "$NT_DIR/node$i" >/dev/null || { echo "init-home failed for node$i" >&2; return 1; }; done
  python3 "$ROOT/scripts/genesis_tool.py" assemble --root "$NT_DIR" --style native ${EXTRA_SET[@]+"${EXTRA_SET[@]}"}
}

startnode() { local i=$1 mode=$2
  ENTROPYCHAIN_MODE="$mode" setsid nohup "$NODE" -cmt-home "$NT_DIR/node$i" >> "$NT_DIR/node$i.log" 2>&1 &
  echo $! > "$NT_DIR/node$i.pid"
}
start() { local mode="${1:-adaptive_v3}"
  for i in $(seq 0 $((N-1))); do startnode "$i" "$mode"; done
  echo "started $N validators, mode=$mode"
}
stop() {
  if [ -n "${1:-}" ]; then kill "$(cat "$NT_DIR/node$1.pid")" 2>/dev/null || true; return; fi
  for i in $(seq 0 $((N-1))); do [ -f "$NT_DIR/node$i.pid" ] && kill "$(cat "$NT_DIR/node$i.pid")" 2>/dev/null || true; done
}
status() {
  for i in $(seq 0 $((N-1))); do
    curl -s "http://127.0.0.1:$((26657+i))/status" | python3 -c "import sys,json;r=json.load(sys.stdin)['result'];print('node$i',r['node_info']['network'],r['sync_info']['latest_block_height'],'catching_up=',r['sync_info']['catching_up'])" 2>/dev/null || echo "node$i DOWN"
  done
}
case "${1:-}" in gen) gen;; start) start "${2:-}";; startnode) startnode "$2" "$3";; stop) stop "${2:-}";; status) status;; *) sed -n 2,14p "$0";; esac
