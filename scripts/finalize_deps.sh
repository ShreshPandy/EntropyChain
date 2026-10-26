#!/usr/bin/env bash
# finalize_deps.sh - run ONCE on a machine with Go module proxy access to produce the authoritative
# go.mod/go.sum, then validate. (The authoring sandbox could not reach proxy.golang.org, so go.sum
# could not be generated there: NOT VERIFIED - ENVIRONMENT LIMITATION.) Commit the result; the Dockerfile
# then builds with -mod=readonly and never re-resolves dependencies.
set -euo pipefail
cd "$(dirname "$0")/.."
. experiments/canonical.env
have="$(go env GOVERSION)"; [ "$have" = "go${GO_VERSION}" ] || { echo "WARNING: go is ${have}, artifact pins go${GO_VERSION}"; }
go mod tidy
go mod verify
go vet ./...
go test ./... -count=1
go build ./...
grep -q "cometbft/cometbft ${COMETBFT_VERSION}" go.mod
echo "OK: go.mod/go.sum finalized for $(go version). Now: git add go.mod go.sum"
