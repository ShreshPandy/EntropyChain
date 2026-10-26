#!/usr/bin/env bash
# lifecycle_test.sh - LIVE lifecycle/regression test on the native 7-validator testbed.
#  1 fresh chain A  2 advance  3 restart ONE validator (same mode) -> catch-up, AppHash/Synchrony agree
#  4 stop all; restart ALL with a DIFFERENT mode on A's database -> every node must REFUSE (exit 3), no AppHash panic
#  5 restart all with the ORIGINAL mode -> chain resumes beyond its previous height
#  6 stop; fresh chain B in a different home -> new genesis hash, starts from height 1, inherits nothing from A
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export EC_NODE_BIN="${EC_NODE_BIN:-/tmp/ec-node}"
OUT="${1:-$ROOT/results/validation/lifecycle_$(date -u +%Y%m%dT%H%M%SZ)}"; mkdir -p "$OUT"
A=/tmp/ec-life-A; B=/tmp/ec-life-B; MODE=adaptive_v3; OTHER=fixed
rm -rf $A $B
res=(); rec() { res+=("$1|$2|$3"); echo "[$2] $1 :: $3" | tee -a "$OUT/lifecycle.log"; }
H() { curl -s "http://127.0.0.1:$((26657+$1))/status" | python3 -c "import sys,json;r=json.load(sys.stdin)['result']['sync_info'];print(r['latest_block_height'],r['catching_up'])" 2>/dev/null || echo "0 true"; }
digest() { curl -s "http://127.0.0.1:$((26657+$1))/abci_query?path=%22/entropy/state%22" | python3 -c "
import sys,json,base64
r=json.load(sys.stdin)['result']['response'];v=json.loads(base64.b64decode(r['value']));print(v['height'],v['state_digest'],v['effective_message_delay_ms'],v['effective_precision_ms'])" 2>/dev/null; }
nt() { NT_DIR="$1" "$ROOT/scripts/native_testnet.sh" "${@:2}"; }
RPCS="$(for i in $(seq 0 6); do printf 'http://127.0.0.1:%d,' $((26657+i)); done | sed 's/,$//')"
waitall() { local target=$1; for _ in $(seq 1 90); do ok=0; for i in $(seq 0 6); do set -- $(H $i); [ "$1" -ge "$target" ] && [ "$2" = False ] && ok=$((ok+1)); done; [ $ok -eq 7 ] && return 0; sleep 1; done; return 1; }
nt $A stop 2>/dev/null; nt $B stop 2>/dev/null

nt $A gen > "$OUT/genA.out" 2>&1; GA=$(python3 -c "import json;print(json.loads(open('$OUT/genA.out').read().strip().splitlines()[-1])['genesis_sha256'])")
nt $A start $MODE >/dev/null
if waitall 10; then rec "fresh chain A: 7 validators reach height >=10 (mode $MODE)" PASS "genesis=$GA"; else rec "fresh chain A start" FAIL "validators did not reach height 10"; fi
V=3; HV=$(H $V | cut -d' ' -f1); nt $A stop $V; sleep 15; HO=$(H 0 | cut -d' ' -f1)
nt $A startnode $V $MODE
CU=0; for _ in $(seq 1 60); do set -- $(H $V); [ "$1" -ge "$HO" ] && [ "$2" = False ] && { CU=1; break; }; sleep 1; done
[ $CU = 1 ] && rec "single validator restart + catch-up (stopped at $HV, chain at $HO)" PASS "victim height $(H $V)" || rec "single validator restart + catch-up" FAIL "no catch-up"
SAME=0; for _ in $(seq 1 40); do rows=(); for i in $(seq 0 6); do rows+=("$(digest $i)"); done; [ "$(printf '%s\n' "${rows[@]}" | awk '{print $1}' | sort -u | wc -l)" = 1 ] && { SAME=1; break; }; sleep 0.3; done
U=$(printf '%s\n' "${rows[@]}" | awk '{print $2,$3,$4}' | sort -u | wc -l)
[ $SAME = 1 ] && [ "$U" = 1 ] && rec "controller digest + effective Synchrony identical on all 7 after restart" PASS "${rows[0]}" || rec "digest agreement after restart" FAIL "same_height=$SAME distinct=$U"
python3 "$ROOT/scripts/verify_tier1.py" --hosts "$RPCS" --min-decisions 1 --report "$OUT/verify_A.json" > "$OUT/verify_A_summary.json" && rec "independent H->H+1 verifier on chain A" PASS "$(cat $OUT/verify_A_summary.json | cut -c1-120)" || rec "verifier on chain A" FAIL "$(cat $OUT/verify_A_summary.json | cut -c1-200)"

HA=$(H 0 | cut -d' ' -f1); nt $A stop; sleep 3
refused=0; panics=0
for i in $(seq 0 6); do
  ENTROPYCHAIN_MODE=$OTHER timeout 20 "$EC_NODE_BIN" -cmt-home $A/node$i > "$OUT/mismatch_node$i.log" 2>&1; rc=$?
  [ $rc -eq 3 ] && grep -q "REFUSING to resume" "$OUT/mismatch_node$i.log" && refused=$((refused+1))
  grep -q "does not match AppHash after replay" "$OUT/mismatch_node$i.log" && panics=$((panics+1))
done
[ $refused -eq 7 ] && [ $panics -eq 0 ] && rec "configuration mismatch ($MODE db started as $OTHER) rejected clearly by all 7, exit code 3, no AppHash panic" PASS "$(grep -h 'REFUSING' $OUT/mismatch_node0.log | cut -c1-230)" || rec "configuration mismatch rejection" FAIL "refused=$refused panics=$panics"

nt $A start $MODE >/dev/null; sleep 5
if waitall $((HA+5)); then rec "resume of chain A with ORIGINAL mode continues past height $HA" PASS "height now $(H 0 | cut -d' ' -f1)"; else rec "resume with original mode" FAIL "no progress"; fi
nt $A stop; sleep 3

nt $B gen > "$OUT/genB.out" 2>&1; GB=$(python3 -c "import json;print(json.loads(open('$OUT/genB.out').read().strip().splitlines()[-1])['genesis_sha256'])")
nt $B start $MODE >/dev/null; sleep 6; HB1=$(H 0 | cut -d' ' -f1)
FRESH=$(grep -c '"\?fresh_chain"\?[= ]true\|fresh_chain=true' $B/node0.log)
if [ "$GA" != "$GB" ] && [ "$HB1" -lt "$HA" ] && [ "$FRESH" -ge 1 ]; then rec "second independent fresh chain B inherits nothing from A" PASS "genesis A=${GA:0:12} B=${GB:0:12}; B height ${HB1} (A reached ${HA}); fresh_chain logged"; else rec "second fresh chain isolation" FAIL "GA=$GA GB=$GB HB1=$HB1 HA=$HA fresh=$FRESH"; fi
FIRST=$(curl -s "http://127.0.0.1:26657/block?height=1" | python3 -c "import sys,json;print(json.load(sys.stdin)['result']['block']['header']['chain_id'])" 2>/dev/null)
nt $B stop
python3 - "$OUT" "${res[@]}" <<'PY'
import json,sys
o=sys.argv[1]; rows=[r.split("|",2) for r in sys.argv[2:]]
rep={"checks":[{"name":n,"result":r,"evidence":e} for n,r,e in [(a[0],a[1],a[2]) for a in rows]]}
rep["overall"]="PASS" if all(c["result"]=="PASS" for c in rep["checks"]) else "FAIL"
json.dump(rep,open(f"{o}/lifecycle_report.json","w"),indent=2); print(rep["overall"])
PY
