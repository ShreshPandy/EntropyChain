#!/usr/bin/env bash
# restart_test.sh - REAL validator process restart integration test (native testbed).
#   1 start 7 validators (adaptive_v3)  2 run load until >=1 real Synchrony update is decided
#   3 stop validator 3  4 keep the chain running (more blocks/updates)  5 restart validator 3
#   6 wait for catch-up  7 compare controller state digests + AppHash + RPC-effective Synchrony on all 7
#   8 keep running and re-verify.   The app persists NOTHING: state must be rebuilt by CometBFT replaying
#   committed blocks (InitChain + FinalizeBlock), so this test proves the reconstruction, not just determinism.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$ROOT/experiments/canonical.env"
MODE="${MODE:-adaptive_v3}"; VICTIM="${VICTIM:-3}"
OUT="${1:-$ROOT/results/validation/restart_$(date -u +%Y%m%dT%H%M%SZ)}"; mkdir -p "$OUT"
export NT_DIR="${NT_DIR:-/tmp/ec-restart}" CMT_BIN="${CMT_BIN:-/tmp/cometbft}" EC_NODE_BIN="${EC_NODE_BIN:-/tmp/ec-node}"
TEMPLATE="${NT_TEMPLATE:-/tmp/ec-template}"
RPCS="$(for i in $(seq 0 6); do printf 'http://127.0.0.1:%d,' $((26657+i)); done | sed 's/,$//')"
h() { curl -s "http://127.0.0.1:$((26657+$1))/status" | python3 -c "import sys,json;r=json.load(sys.stdin)['result']['sync_info'];print(r['latest_block_height'],r['catching_up'])" 2>/dev/null || echo "0 true"; }
digest() { curl -s "http://127.0.0.1:$((26657+$1))/abci_query?path=%22/entropy/state%22" | python3 -c "
import sys,json,base64
r=json.load(sys.stdin)['result']['response'];v=json.loads(base64.b64decode(r['value']));print(v['height'],v['state_digest'],v['effective_message_delay_ms'],v['effective_precision_ms'])" 2>/dev/null; }
log() { echo "$(date -u +%H:%M:%S) $*" | tee -a "$OUT/restart.log"; }

[ -d "$TEMPLATE" ] || NT_DIR="$TEMPLATE" "$ROOT/scripts/native_testnet.sh" gen >/dev/null
"$ROOT/scripts/native_testnet.sh" stop; sleep 1; rm -rf "$NT_DIR"; cp -r "$TEMPLATE" "$NT_DIR"
"$ROOT/scripts/native_testnet.sh" start "$MODE" >/dev/null
for _ in $(seq 1 60); do set -- $(h 0); [ "$1" -ge 5 ] && break; sleep 1; done
python3 "$ROOT/scripts/traffic_generator.py" --rpc-hosts "$RPCS" --phases "0:110:60" --start-epoch "$(python3 -c 'import time;print(time.time()+1)')" --seed 7 --log-csv "$OUT/traffic.csv" > "$OUT/traffic.out" 2>&1 &
TP=$!
sleep 25; log "pre-stop heights: $(for i in 0 1 2 3 4 5 6; do echo -n "n$i=$(h $i | cut -d' ' -f1) "; done)"
PRE_H=$(h $VICTIM | cut -d' ' -f1); PRE_DIGEST="$(digest $VICTIM)"; log "victim pre-stop controller state: $PRE_DIGEST"
"$ROOT/scripts/native_testnet.sh" stop "$VICTIM"; log "validator $VICTIM STOPPED at height $PRE_H"
sleep 25
OTHER_H=$(h 0 | cut -d' ' -f1); log "chain continued without victim: height now $OTHER_H (was $PRE_H)"
"$ROOT/scripts/native_testnet.sh" startnode "$VICTIM" "$MODE"; log "validator $VICTIM RESTARTED"
CAUGHT=0; for _ in $(seq 1 90); do set -- $(h $VICTIM); if [ "$1" -ge "$OTHER_H" ] && [ "$2" = "False" ]; then CAUGHT=1; break; fi; sleep 1; done
log "victim caught up: $CAUGHT (height $(h $VICTIM))"
# all 7 must report the identical controller digest at the same height (retry: heights move)
SAME=0; for _ in $(seq 1 40); do
  rows=(); for i in 0 1 2 3 4 5 6; do rows+=("$(digest $i)"); done
  if [ "$(printf '%s\n' "${rows[@]}" | awk '{print $1}' | sort -u | wc -l)" = 1 ] && [ -n "${rows[0]}" ]; then SAME=1; break; fi; sleep 0.3; done
printf '%s\n' "${rows[@]}" > "$OUT/digests_after_restart.txt"
UNIQ=$(printf '%s\n' "${rows[@]}" | awk '{print $2,$3,$4}' | sort -u | wc -l)
log "controller state at common height (digest, effective MD ms, effective Precision ms) distinct tuples: $UNIQ (same_height_sample=$SAME)"
wait $TP 2>/dev/null; sleep 5
python3 "$ROOT/scripts/verify_tier1.py" --hosts "$RPCS" --from-height 1 --min-decisions 2 --report "$OUT/verify_tier1.json" > "$OUT/verify_summary.json"; VRC=$?
# AppHash agreement for every height the victim stored (header.app_hash identical on all 7)
python3 - "$OUT" <<'PY'
import json,sys,urllib.request
out=sys.argv[1]; top=min(int(json.load(urllib.request.urlopen(f"http://127.0.0.1:{26657+i}/status"))["result"]["sync_info"]["latest_block_height"]) for i in range(7))-1
bad=[]
for H in range(2,top+1):
    s={json.load(urllib.request.urlopen(f"http://127.0.0.1:{26657+i}/block?height={H}"))["result"]["block"]["header"]["app_hash"] for i in range(7)}
    if len(s)!=1: bad.append(H)
json.dump({"heights_compared":[2,top],"apphash_mismatch_heights":bad},open(f"{out}/apphash_agreement.json","w"))
print("apphash mismatches:",bad)
PY
APPH_OK=$(python3 -c "import json;print(int(not json.load(open('$OUT/apphash_agreement.json'))['apphash_mismatch_heights']))")
REPLAYS=$(grep -c "msg=init_chain" "$NT_DIR/node$VICTIM.log")
log "victim init_chain log lines (2 expected: first start + replay after restart): $REPLAYS"
RES=FAIL; [ "$CAUGHT" = 1 ] && [ "$SAME" = 1 ] && [ "$UNIQ" = 1 ] && [ "$VRC" = 0 ] && [ "$APPH_OK" = 1 ] && [ "$REPLAYS" -ge 2 ] && RES=PASS
python3 - "$OUT" "$RES" "$PRE_H" "$OTHER_H" "$CAUGHT" "$SAME" "$UNIQ" "$VRC" "$APPH_OK" "$REPLAYS" <<'PY'
import json,sys
o,res,pre,oth,c,s,u,v,a,r=sys.argv[1:]
json.dump({"result":res,"victim_height_at_stop":int(pre),"chain_height_while_victim_down":int(oth),"victim_caught_up":c=="1","same_height_digest_sample":s=="1","distinct_controller_state_tuples_across_7":int(u),"verify_tier1_pass":v=="0","apphash_agrees_all_heights":a=="1","victim_init_chain_log_lines":int(r)},open(f"{o}/restart_report.json","w"),indent=2)
PY
"$ROOT/scripts/native_testnet.sh" stop; cat "$OUT/restart_report.json"
[ "$RES" = PASS ]
