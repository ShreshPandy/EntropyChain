#!/usr/bin/env bash
# calibrate_throughput.sh - controlled TPS progression (fixed mode, no fault) to find the sustainable stress rate.
#   scripts/calibrate_throughput.sh "100 150 200 250 300 400 500" [step_seconds=30] [outdir=results/validation/calibration_<UTC>]
# Same testnet template, seed, tx size and mempool config as the real arms. Each step is a FRESH chain.
# Verdict per rate: scripts/calibration_report.py (sustainable iff failure<1%, no stall>10s, mempool peak<50% of cap, committed>=95% of accepted).
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RATES="${1:-100 150 200 250 300 400 500}"; STEP="${2:-30}"; OUT="${3:-$ROOT/results/validation/calibration_$(date -u +%Y%m%dT%H%M%SZ)}"
mkdir -p "$OUT"
for r in $RATES; do
  echo ">> calibration step ${r} TPS for ${STEP}s"
  bash "$ROOT/scripts/run_experiment.sh" fixed "cal_${r}tps" --no-fault --phases "0:${STEP}:${r}" --tick-ms "${CAL_TICK_MS:-0}" --seed 1 --root "$OUT" > "$OUT/step_${r}.out" 2>&1
done
python3 "$ROOT/scripts/calibration_report.py" "$OUT" > "$OUT/calibration_report.json" && cat "$OUT/calibration_report.json"
