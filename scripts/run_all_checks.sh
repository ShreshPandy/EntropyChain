#!/usr/bin/env bash
# run_all_checks.sh - runs the static/unit/consistency checks and records REAL outcomes in results/validation/checks_latest.json.
# Anything that cannot run is recorded NOT RUN / NOT VERIFIED with the reason - never PASS.
# Set EC_SANDBOX_DEPS=1 only in an environment whose Go modules were substituted (no module-proxy access): `go mod verify` is then NOT VERIFIED.
set -uo pipefail
cd "$(dirname "$0")/.."
mkdir -p results/validation/test_outputs
OUT=results/validation/test_outputs; checks=()
add() { checks+=("$1|$2|$3"); echo "[$2] $1 :: $3"; }
run() { # name cmd...
  local n="$1"; shift; local f="$OUT/$(echo "$n" | tr ' /' '__').txt"
  if "$@" > "$f" 2>&1; then add "$n" PASS "$(tail -1 "$f" | cut -c1-160)"; else add "$n" FAIL "see $f: $(tail -2 "$f" | tr '\n' ' ' | cut -c1-200)"; fi
}
if command -v go >/dev/null; then
  { echo "# $(go version)"; } > "$OUT/go_version.txt"
  [ -z "$(gofmt -l . 2>/dev/null)" ] && add "gofmt" PASS "no unformatted files" || add "gofmt" FAIL "$(gofmt -l . | head -3 | tr '\n' ' ')"
  run "go vet" go vet ./...
  run "go build" go build ./...
  run "go test" go test ./... -count=1
  if [ "${EC_SANDBOX_DEPS:-0}" = 1 ]; then add "go mod verify" "NOT VERIFIED" "sandbox used substituted module sources (no proxy access); run 'go mod verify' on a networked machine"; else run "go mod verify" go mod verify; fi
else for n in gofmt "go vet" "go build" "go test" "go mod verify"; do add "$n" "NOT RUN" "go toolchain not on PATH"; done; fi
run "python tests" python3 -m unittest discover -s tests
run "consistency" bash scripts/check_consistency.sh
if command -v docker >/dev/null; then
  TESTNET_DIR=/tmp/ec-compose-check run "docker compose config" docker compose config -q
  run "docker image build" docker build -t entropychain-node:local .
else add "docker compose config" "NOT RUN" "docker not available here; run: TESTNET_DIR=./testnets/x docker compose config -q"; add "docker image build" "NOT RUN" "docker not available here; run: docker build -t entropychain-node:local ."; fi
python3 - "${checks[@]}" <<'PY'
import json,sys,time
rows=[a.split("|",2) for a in sys.argv[1:]]
json.dump({"generated_utc":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"checks":[{"name":n,"status":s,"detail":d} for n,s,d in rows]},open("results/validation/checks_latest.json","w"),indent=2)
PY
! printf '%s\n' "${checks[@]}" | grep -q '|FAIL|'
