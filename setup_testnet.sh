#!/usr/bin/env bash
# setup_testnet.sh - creates a FRESH, isolated 7-validator Docker testnet directory (never reuses or deletes state).
#   ./setup_testnet.sh [TESTNET_DIR]          default: ./testnets/<UTC timestamp>
# Keys/config are generated INSIDE the project's own application image (entropychain-node -init-home); the upstream
# cometbft/cometbft image is NOT needed. Then genesis_tool.py writes one common genesis (equal power, 1s/500ms
# Synchrony, PBTS + vote extensions from height 1) and validates it. Prints TESTNET_DIR for docker compose.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${ROOT_DIR}/experiments/canonical.env"
TESTNET_DIR="${1:-${ROOT_DIR}/testnets/$(date -u +%Y%m%dT%H%M%SZ)}"
IMAGE="${ENTROPYCHAIN_IMAGE:-entropychain-node:local}"
PY="$(command -v python3 || command -v python || true)"; [ -n "$PY" ] || { echo "python3 required" >&2; exit 1; }
command -v docker >/dev/null || { echo "docker required" >&2; exit 1; }
[ -e "$TESTNET_DIR" ] && { echo "REFUSING: $TESTNET_DIR already exists. A fresh experiment needs a NEW directory (old state is never reused or deleted)." >&2; exit 2; }
docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo ">> building $IMAGE"; docker build -t "$IMAGE" --build-arg COMETBFT_VERSION="$COMETBFT_VERSION" "$ROOT_DIR"; }
mkdir -p "$TESTNET_DIR"
dpath() { local p="$1"; if [[ "$p" =~ ^/([a-zA-Z])/(.*)$ ]]; then echo "//${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"; else echo "$p"; fi; }  # Git Bash -> Docker Desktop
for i in $(seq 0 $((NUM_VALIDATORS - 1))); do
  mkdir -p "$TESTNET_DIR/node$i"
  docker run --rm --user root -v "$(dpath "$TESTNET_DIR/node$i"):/cometbft" "$IMAGE" -init-home /cometbft >/dev/null
done
"$PY" "${ROOT_DIR}/scripts/genesis_tool.py" assemble --root "$TESTNET_DIR" --style docker
"$PY" "${ROOT_DIR}/scripts/genesis_tool.py" validate --root "$TESTNET_DIR"
echo "TESTNET_DIR=$TESTNET_DIR"
echo ">> next: TESTNET_DIR=\"$TESTNET_DIR\" ENTROPYCHAIN_MODE=adaptive_v3 docker compose up -d   (or use scripts/run_docker_experiment.ps1)"
