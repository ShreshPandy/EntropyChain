#!/usr/bin/env bash
# run_experiment.sh - ONE matched run on the NATIVE 7-validator testbed (Linux / WSL2).
#   scripts/run_experiment.sh <fixed|adaptive_v1|adaptive_v3> <run_id> [--class pilot|smoke|research] [--no-fault]
#        [--phases "a:b:tps,..."] [--seed N] [--max-in-flight N] [--fault-start S] [--fault-end S] [--root DIR] [--tx-size B]
# FRESH-EXPERIMENT semantics: every run gets a NEW disposable node home copied from the pristine template
# (identical genesis/keys across arms by design - testbed keys, not secrets). It never reuses a previous run's
# databases, never overwrites an existing results/<mode>/<run_id>, and never deletes anything outside its own run home.
# Output: <root>/<mode>/<run_id>/{status.json,raw,logs,analysis,verification,manifest.json,validity.json}
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$ROOT/experiments/canonical.env"
MODE="${1:?mode}"; RUN_ID="${2:?run id}"; shift 2
case "$MODE" in fixed|adaptive_v1|adaptive_v3) ;; *) echo "unknown mode $MODE" >&2; exit 2;; esac
[[ "$RUN_ID" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || { echo "invalid run id (allowed: A-Za-z0-9._- , max 64)" >&2; exit 2; }
FAULT=1; PHASES="0:100:100,100:150:500,150:220:100"; SEED=1; MIF=200; FS=100; FE=150; OUTROOT="$ROOT/results"; TXB=250; RCLASS=pilot; TICK=0
while [ $# -gt 0 ]; do case "$1" in
  --no-fault) FAULT=0;; --phases) PHASES="$2"; shift;; --seed) SEED="$2"; shift;; --max-in-flight) MIF="$2"; shift;;
  --fault-start) FS="$2"; shift;; --fault-end) FE="$2"; shift;; --root) OUTROOT="$2"; shift;; --tx-size) TXB="$2"; shift;;
  --class) RCLASS="$2"; shift;; --tick-ms) TICK="$2"; shift;;
  *) echo "unknown arg $1" >&2; exit 2;; esac; shift; done
case "$TICK" in ''|*[!0-9.]*) echo "--tick-ms must be a non-negative number" >&2; exit 2;; esac
case "$RCLASS" in pilot|smoke|research) ;; *) echo "--class must be pilot|smoke|research" >&2; exit 2;; esac
NODE="${EC_NODE_BIN:-/tmp/ec-node}"; TEMPLATE="${NT_TEMPLATE:-/tmp/ec-template}"; RUN_HOME="${NT_RUN_BASE:-/tmp}/ec-run-${MODE}-${RUN_ID}"
OUT="$OUTROOT/$MODE/$RUN_ID"
[ -e "$OUT" ] && { echo "REFUSING: $OUT already exists; results are never overwritten. Choose a new run id." >&2; exit 2; }
[ -e "$RUN_HOME" ] && { echo "REFUSING: run home $RUN_HOME already exists (stale state must not be inherited)." >&2; exit 2; }
mkdir -p "$OUT"/{raw,logs,analysis,verification}
DURATION="$(python3 -c "print(int(max(float(c.split(':')[1]) for c in '$PHASES'.split(','))))")"
RPCS="$(for i in $(seq 0 $((NUM_VALIDATORS-1))); do printf 'http://127.0.0.1:%d,' $((26657+i)); done | sed 's/,$//')"
export NT_DIR="$RUN_HOME" EC_NODE_BIN="$NODE" CHAOS_TARGET=native CHAOS_LOG="$OUT/logs/chaos_events.log"
SPID=""; CPID=""; TPID=""; DONE=0; FAILSTAGE=""

status() { # status <stage> [k=v ...]  (atomic write)
  python3 - "$OUT/status.json" "$1" "${@:2}" <<'PY'
import json,sys,time,os
p,stage=sys.argv[1],sys.argv[2]; d={}
try: d=json.load(open(p))
except Exception: pass
d["stage"]=stage; d["updated_utc"]=time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())
for kv in sys.argv[3:]:
    k,v=kv.split("=",1)
    try: v=json.loads(v)
    except Exception: pass
    d[k]=v
json.dump(d,open(p+".tmp","w")); os.replace(p+".tmp",p)
PY
}
cleanup() { # always: remove faults, verify firewall state, stop this run's testbed
  [ -n "$TPID" ] && kill "$TPID" 2>/dev/null
  [ -n "$SPID" ] && kill "$SPID" 2>/dev/null
  [ -n "$CPID" ] && kill "$CPID" 2>/dev/null

  local cleanup_failed=0
  if [ "$FAULT" -eq 1 ]; then
    "$ROOT/chaos.sh" remove >> "$OUT/logs/chaos_events.log" 2>&1 || cleanup_failed=1
    "$ROOT/chaos.sh" status > "$OUT/logs/chaos_final_status.txt" 2>&1 || cleanup_failed=1
    if grep -q 'ACTIVE packet-loss rules' "$OUT/logs/chaos_final_status.txt"; then
      cleanup_failed=1
    fi
    if [ "$cleanup_failed" -ne 0 ]; then
      echo "ERROR: emergency firewall cleanup/status verification failed" >&2
      status cleanup_failed "firewall_cleanup_verified=false"
    fi
  fi

  "$ROOT/scripts/native_testnet.sh" stop >/dev/null 2>&1 || cleanup_failed=1
  if [ "$DONE" -eq 0 ]; then
    status failed "failed_stage=\"${FAILSTAGE:-unknown}\"" "error=\"run aborted before completion\""
  fi
}
trap cleanup EXIT
die() { FAILSTAGE="$1"; echo "FAIL[$1]: $2" >&2; status failed "failed_stage=\"$1\"" "error=\"$2\""; DONE=2; exit 1; }
rpch() { curl -s "http://127.0.0.1:$((26657+$1))/status" | python3 -c "import sys,json;r=json.load(sys.stdin)['result']['sync_info'];print(r['latest_block_height'],r['catching_up'])" 2>/dev/null || echo "0 true"; }

status validating_config "mode=\"$MODE\"" "run_id=\"$RUN_ID\"" "run_class=\"$RCLASS\"" "seed=$SEED" "planned_duration_s=$DURATION" "fault_planned=$FAULT" "validators_ready=0" "tick_ms=$TICK"
[ -x "$NODE" ] || die validating_config "node binary $NODE not found"
[ -d "$TEMPLATE" ] || { NT_DIR="$TEMPLATE" "$ROOT/scripts/native_testnet.sh" gen >/dev/null || die validating_config "template generation failed"; }
python3 "$ROOT/scripts/genesis_tool.py" validate --root "$TEMPLATE" > "$OUT/logs/genesis_validate.json" || die validating_config "template genesis invalid"
ENTROPYCHAIN_MODE="$MODE" "$NODE" -print-config > "$OUT/raw/controller_config.json" || die validating_config "controller config rejected"
CFGHASH="$(python3 -c "import json;print(json.load(open('$OUT/raw/controller_config.json'))['config_hash'])")"
if [ $FAULT -eq 1 ]; then CHAOS_LOG="$OUT/logs/chaos_selftest_events.log" "$ROOT/chaos.sh" selftest > "$OUT/logs/chaos_selftest.txt" 2>&1 || die fault_preflight "fault injector selftest failed (see logs/chaos_selftest.txt); the packet-loss fault cannot be installed"; fi

status starting_validators
"$ROOT/scripts/native_testnet.sh" stop >/dev/null 2>&1; sleep 1
cp -r "$TEMPLATE" "$RUN_HOME" || die starting_validators "could not create run home"
GENESIS_HASH="$(sha256sum "$RUN_HOME/node0/config/genesis.json" | cut -d' ' -f1)"
python3 "$ROOT/scripts/genesis_tool.py" validate --root "$RUN_HOME" > "$OUT/logs/genesis_run_validate.json" || die starting_validators "run-home genesis invalid"
"$ROOT/scripts/native_testnet.sh" start "$MODE" >/dev/null

status waiting_readiness
READY_TS=""; ok=0
for _ in $(seq 1 90); do
  ok=0; for i in $(seq 0 $((NUM_VALIDATORS-1))); do set -- $(rpch $i); [ "${1:-0}" -ge 3 ] && [ "$2" = False ] && ok=$((ok+1)); done
  status waiting_readiness "validators_ready=$ok"
  [ $ok -eq $NUM_VALIDATORS ] && { READY_TS=$(date -u +%Y-%m-%dT%H:%M:%SZ); break; }; sleep 1; done
[ $ok -eq $NUM_VALIDATORS ] || die waiting_readiness "only $ok/$NUM_VALIDATORS validators ready (height>=3, catching_up=false) within 90 s"
# every validator must run the REQUESTED mode and the same chain
for i in $(seq 0 $((NUM_VALIDATORS-1))); do
  m=$(curl -s "http://127.0.0.1:$((26657+i))/abci_query?path=%22/entropy/state%22" | python3 -c "import sys,json,base64;print(json.loads(base64.b64decode(json.load(sys.stdin)['result']['response']['value']))['controller_mode'])" 2>/dev/null)
  [ "$m" = "$MODE" ] || die mode_verification "validator-$i reports mode '$m' instead of '$MODE'"
done
CIDS=$(for i in $(seq 0 $((NUM_VALIDATORS-1))); do curl -s "http://127.0.0.1:$((26657+i))/status" | python3 -c "import sys,json;print(json.load(sys.stdin)['result']['node_info']['network'])"; done | sort -u | wc -l)
[ "$CIDS" = 1 ] || die readiness "validators disagree on chain id"
START_HEIGHT=$(rpch 0 | cut -d' ' -f1)

# ONE authoritative T0, taken at a single instant in BOTH clocks and shared by every process.
# T0 stays an integer epoch (CSV timestamps, analysis); T0_MONO is the same instant on CLOCK_MONOTONIC.
# Traffic and chaos schedule on T0_MONO, so CLOCK_REALTIME steps cannot move phases or the fault window.
read -r T0 T0_MONO < <(python3 - <<'PY'
import time
w0 = time.time(); m = time.monotonic(); w1 = time.time()
w = (w0 + w1) / 2.0
t0 = int(w) + 15
print(t0, f"{m + (t0 - w):.6f}")
PY
)
[ -n "${T0:-}" ] && [ -n "${T0_MONO:-}" ] || die running_workload "could not establish T0 / T0_MONO"
export CHAOS_T0_MONO="$T0_MONO"
START_TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)
status running_workload "t0_epoch=$T0" "start_height=$START_HEIGHT" "ready_utc=\"$READY_TS\"" "validators_ready=$NUM_VALIDATORS" "t0_mono_s=$T0_MONO"
python3 "$ROOT/scripts/sample_metrics.py" --hosts "$RPCS" --out "$OUT/raw/mempool_samples.csv" --duration $((DURATION+25)) & SPID=$!
if [ $FAULT -eq 1 ]; then "$ROOT/chaos.sh" schedule "$T0" "$FS" "$FE" > "$OUT/logs/chaos_schedule.out" 2>&1 & CPID=$!; fi
taskset -c 11 python3 "$ROOT/scripts/traffic_generator.py" --rpc-hosts "$RPCS" --start-epoch "$T0" --start-mono "$T0_MONO" --phases "$PHASES" --tick-ms "$TICK" --seed "$SEED" --max-in-flight "$MIF" --tx-size-bytes "$TXB" \
  --log-csv "$OUT/raw/traffic_send_log.csv" --manifest-out "$OUT/raw/traffic_manifest.json" > "$OUT/logs/traffic.out" 2>&1 & TPID=$!
wait "$TPID"; TRC=$?; TPID=""
[ $TRC -eq 0 ] || die running_workload "traffic generator exited with code $TRC (see logs/traffic.out)"
status draining; sleep 15
if [ $FAULT -eq 1 ]; then wait "$CPID" 2>/dev/null; CRC=$?; CPID=""; [ $CRC -eq 0 ] || die fault_injection "fault scheduler exited with code $CRC; fault window INVALID (see logs/chaos_schedule.out)"; fi
END_TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)
wait "$SPID" 2>/dev/null; SPID=""
END_HEIGHT=$(rpch 0 | cut -d' ' -f1)
# Verify and collect over the SAME fixed height range (blocks keep being produced while verification runs).
VERIFY_TO=$((END_HEIGHT - 2))
[ "$VERIFY_TO" -ge "$START_HEIGHT" ] || die verifying "chain height $END_HEIGHT too low to verify (start $START_HEIGHT)"

status verifying "end_height=$END_HEIGHT"
EXPECT=""; [ "$MODE" = fixed ] && EXPECT="--expect-none"
python3 "$ROOT/scripts/verify_tier1.py" --hosts "$RPCS" --from-height 1 --to-height "$VERIFY_TO" --min-decisions 0 $EXPECT --report "$OUT/verification/verify_tier1.json" --csv-out "$OUT/verification/rpc_effective_synchrony.csv" > "$OUT/verification/verify_summary.json"; VRC=$?
status collecting
python3 "$ROOT/scripts/analyze_and_plot.py" collect --rpc http://127.0.0.1:26657 --label "$MODE" --t0-epoch "$T0" --start-height "$START_HEIGHT" --end-height "$VERIFY_TO" \
  --verification-csv "$OUT/verification/rpc_effective_synchrony.csv" --out "$OUT/analysis/per_height.csv" \
  --tx-audit-out "$OUT/analysis/tx_audit.csv" > "$OUT/analysis/collect_summary.json" || die collecting "collector failed"
for i in $(seq 0 $((NUM_VALIDATORS-1))); do cp "$RUN_HOME/node$i.log" "$OUT/logs/node$i.log" 2>/dev/null; done
"$ROOT/scripts/native_testnet.sh" stop >/dev/null 2>&1; sleep 2
if [ "$FAULT" -eq 1 ]; then
  "$ROOT/chaos.sh" remove >> "$OUT/logs/chaos_events.log" 2>&1 || die fault_cleanup "could not remove all chaos rules"
  "$ROOT/chaos.sh" status > "$OUT/logs/chaos_final_status.txt" 2>&1 || die fault_cleanup "chaos status reports active rules"
  grep -q 'ACTIVE packet-loss rules' "$OUT/logs/chaos_final_status.txt" && die fault_cleanup "active chaos rules remain after removal"
fi
CANONICAL_GO="${HOME}/.local/go1.24.13/bin/go"
if [ -x "$CANONICAL_GO" ]; then
  GOV="$("$CANONICAL_GO" version)"
else
  GOV="go: canonical Go 1.24.13 unavailable"
fi
MEMPOOL_CAPACITY="$(python3 - "$RUN_HOME/node0/config/config.toml" <<'PYCFG'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
section = None
for line in text.splitlines():
    m = re.match(r"^\s*\[([^]]+)\]\s*$", line)
    if m:
        section = m.group(1).strip()
    elif section == "mempool":
        m = re.match(r"^\s*size\s*=\s*(\d+)\s*(?:#.*)?$", line)
        if m:
            print(m.group(1))
            break
else:
    raise SystemExit("could not read [mempool].size from run config")
PYCFG
)" || die manifest "could not determine mempool capacity from run config"
python3 "$ROOT/scripts/write_manifest.py" --out "$OUT" --mode "$MODE" --run-id "$RUN_ID" --seed "$SEED" --max-in-flight "$MIF" --phases "$PHASES" --fault "$FAULT" \
  --fault-start "$FS" --fault-end "$FE" --t0 "$T0" --start-ts "$START_TS" --end-ts "$END_TS" --genesis-hash "$GENESIS_HASH" --verifier-rc "$VRC" \
  --start-height "$START_HEIGHT" --end-height "$END_HEIGHT" --tx-size "$TXB" --run-class "$RCLASS" --config-hash "$CFGHASH" --ready-utc "$READY_TS" \
  --go-version "$GOV" --testbed "native localhost processes (no Docker)" --mempool-capacity "$MEMPOOL_CAPACITY" || die manifest "manifest writer failed"
status classifying
python3 "$ROOT/scripts/classify_run.py" "$OUT" > "$OUT/validity.json"; CRC=$?
DONE=1; status complete "valid=$([ $CRC -eq 0 ] && echo true || echo false)" "end_height=$END_HEIGHT"
python3 -c "import json;v=json.load(open('$OUT/validity.json'));print(json.dumps({'mode':'$MODE','run':'$RUN_ID','class':'$RCLASS','valid':v['valid'],'invalid_reasons':v['invalid_reasons'],'start_height':$START_HEIGHT,'end_height':$END_HEIGHT}))"
exit "$CRC"
