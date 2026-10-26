#!/usr/bin/env bash
# check_consistency.sh - fails if stale/contradictory configuration survives anywhere.
# (Historical results/ and *.before_tier1_update files are intentionally excluded.)
set -uo pipefail
cd "$(dirname "$0")/.."
rc=0
bad() { echo "CONSISTENCY FAIL: $*"; rc=1; }
FILES=$(find . -type f \( -name '*.go' -o -name '*.sh' -o -name '*.py' -o -name '*.yml' -o -name 'Dockerfile' -o -name '*.md' -o -name '*.env' \) \
        -not -path './results/*' -not -path './testnet*' -not -name '*.before_tier1_update' -not -name 'FINAL_AUDIT.md' -not -name 'AUDIT_PHASE0.md' -not -name 'PROGRESS.md' -not -name 'check_consistency.sh')
# 1. legacy mode variable only allowed where explicitly marked as legacy
grep -nE "ENTROPYCHAIN_ADAPTIVE([^_A-Z]|$)" $FILES | grep -vi "legacy" && bad "ENTROPYCHAIN_ADAPTIVE referenced without 'legacy' marking"
# 2. contradictory initial synchrony (500ms/250ms as an INITIAL value)
grep -nE "GENESIS_MESSAGE_DELAY_NS|500000000.*# *500ms.*genesis|initial.*250ms" $FILES && bad "stale 500ms/250ms initial Synchrony"
# 3. no go mod tidy in Docker build
grep -n "RUN.*go mod tidy" Dockerfile && bad "Dockerfile runs go mod tidy"
# 4. Docker Go image pinned to canonical GO_VERSION
. experiments/canonical.env
grep -q "golang:${GO_VERSION}-bookworm" Dockerfile || bad "Dockerfile Go image not pinned to ${GO_VERSION}"
grep -q "cometbft/cometbft v${COMETBFT_VERSION#v}" go.mod || bad "go.mod CometBFT version != ${COMETBFT_VERSION}"
# 5. netem/latency claims
grep -n "netem_delay\|APPLY_MECHANISM" $FILES && bad "stale netem mechanism referenced"
[ $rc -eq 0 ] && echo "CONSISTENCY PASS"
exit $rc
