> **Note:** this file is the audit of the PREVIOUS engineering pass (native sandbox, before the AppHash-replay fix, frontend and lifecycle guard). It is kept for provenance. The current state is in `VALIDATION_REPORT.md`; where they disagree, `VALIDATION_REPORT.md` is authoritative. In particular the `go.sum` item below is superseded: the researcher's own `go.sum` is now committed.

# FINAL AUDIT — EntropyChain research application

**Verdict: NOT READY for authoritative paper results.** The Tier-1 mechanism (real `ConsensusParams.Synchrony` updates,
H → H+1, seven-validator agreement, restart reconstruction) is demonstrated on a native 7-validator CometBFT v1.0.1 testbed.
The reproducibility gates that need Docker, Windows/WSL2 and a Go module proxy could not be closed in the authoring environment and are marked NOT VERIFIED.
All numbers below were measured in this environment (1 vCPU, native localhost processes). Nothing is invented.

## 1. Files inspected
All supplied files: go.mod, Dockerfile, docker-compose.yml, setup_testnet.sh, chaos.sh, main.go, app/{app,aggregation,entropy,entropy_test}.go,
app/app.go.before_tier1_update, scripts/{traffic_generator,analyze_and_plot}.py, README.md, results/*. CometBFT v1.0.1 and cometbft/api v1.0.0 sources were read for the real types.

## 2. Architecture / Synchrony update audit — PASS
`FinalizeBlockResponse.ConsensusParamUpdates{Synchrony{MessageDelay,Precision}}` is returned only in adaptive modes and only for Synchrony (unit test asserts all other sub-messages nil).
v1.0.1 applies it from H+1. Evidence: `verify_tier1.py` (RPC `/consensus_params` on all 7 validators, every height, no check limit):

| run | mode | verifier | updates seen = checked = passed |
|---|---|---|---|
| primary_run1 | fixed | PASS | 0 (baseline: required zero) |
| primary_run1 | adaptive_v1 | PASS | 26 |
| primary_run1 | adaptive_v3 | PASS | 65 |
| primary_run2 | fixed | PASS | 0 |
| primary_run2 | adaptive_v1 | PASS | 27 |
| primary_run2 | adaptive_v3 | PASS | 73 |
Per-height RPC-verified effective values are in `results/<mode>/<run>/verification/rpc_effective_synchrony.csv`.

## 3. Controller audit
Mathematics preserved as specified (entropy components, variance weights, EWMA, hysteresis, dwell, sigmoid, optional derivative — default off).
**Findings (not changed):** (a) HL\* is scale-free, so jitter of a few ms gives HL\*≈0.97 and Hs is HIGH even in the fixed arm (mean Hs 0.70/0.67); (b) Hvote_conf is structurally 0 (a single precommit outcome);
(c) v1 constants (5-sample MA, ±0.05 band, symmetric dwell, linear map) are the implementer's reading of the spec; (d) the update safeguards (10 ms quantum, 50 ms min step, 1-height min interval) are documented additions.

## 4. Security audit — PASS (with stated limits)
Raw signed extensions travel in txs[0]; ProcessProposal and FinalizeBlock re-verify signature, validator membership, canonical-commit membership, height, round, ordering/duplicates and payload bounds, then recompute the aggregate.
Unit tests reject: forged/edited latency, bad signature, wrong round/height, duplicate, misordered, unknown validator, missing extension, out-of-range latency, validator absent from commit, missing aggregation tx.
Limits: telemetry is authenticated **self-report** (not proof of true latency); a proposer may **omit** valid signed observations; `rho_vote` is recorded.

## 5. Determinism / restart audit
Pure controller, sorted iteration, state digest returned as AppHash; replay test produces identical digests and AppHashes (unit). **Live restart** (`results/validation/restart_run1/`): validator 3 stopped at height 27, chain advanced to 41, validator restarted and caught up;
all 7 controller digests/effective Synchrony identical; AppHash identical for every compared height; `verify_tier1` PASS (≥2 decisions); victim log shows a second `init_chain` (replay). **PASS.** The app persists nothing by design; reconstruction by CometBFT replay was proven live.
(Digest equality ≠ persistence proof; the live restart is the persistence proof.)

## 6. Testnet audit
Native: 7 validators, identical genesis (hash recorded per manifest), common 1s/500ms, PBTS and vote extensions from height 1, RPC 26657–26663 — PASS. Docker: scripts rewritten, **NOT VERIFIED — ENVIRONMENT LIMITATION (no Docker)**.

## 7. Traffic generator audit — PASS
`--seed`, `--max-in-flight`, URL normalisation, deterministic payloads, manifest. 3 unit tests. Matched runs: 42,000/42,000 HTTP 200 in 5 of 6 runs.

## 8. Fault-injection audit — PASS (native), Docker NOT VERIFIED
20% random TCP packet loss, validators 5 and 6, P2P ports, INPUT+OUTPUT. primary_run1 fixed arm: applied at +100 s, removed at +150 s (±0.4 s), 18,181 and 4,650 packets dropped while active; all runs end with “NO chaos rules active (clean)”. This is packet loss, not latency (netem unavailable here).
Observation: no arm showed any round change (FR=0) during the fault, and block interval stayed ≈1.2 s.

## 9. Throughput calibration — PASS for this sandbox only
100–600 TPS sustainable (500: 25,000/25,000, mempool peak 896/5000); 800 TPS not (1,260/40,000 failures). Must be repeated on the Docker host. Historical Docker 500 TPS run = overload result, not consensus failure.
**Anomaly:** primary_run1 adaptive_v1 reached the 5000-tx mempool cap (93 HTTP failures) and committed 49,239 txs (> 41,907 accepted), consistent with duplicate inclusion (the app does not de-duplicate). Not reproduced in run 2, nor in an identical-seed rerun (`results/adaptive_v1/primary_run1_repeat`: 42,000/42,000 accepted and committed, 0 duplicates, mempool peak 832, 0 failures, 17/17 decisions verified). Cause of the one-off is UNKNOWN (duplicate inclusion is a hypothesis, not demonstrated; run 1 predates duplicate counting). The collector now counts `num_duplicate_txs`; run 1 data predates that column. Run 1 v1 throughput must not be used as a result; the repeat is the usable v1 seed-1 data point.

## 10. Measured comparison (two matched runs, native, 1 vCPU) — descriptive only
| | fixed | adaptive_v1 | adaptive_v3 |
|---|---|---|---|
| run1 mean block interval (s) | 1.207 | 1.206 | 1.189 |
| run2 mean block interval (s) | 1.207 | 1.199 | 1.205 |
| run1/run2 round-change rate | 0 / 0 | 0 / 0 | 0 / 0 |
| run1/run2 Synchrony updates | 0 / 0 | 25 / 26 | 64 / 72 |
| run1/run2 committed (of 42,000 sent) | 42,000 / 42,000 | 49,239* / 41,978 | 42,000 / 42,000 |
\*anomalous (see §9). Differences are within run-to-run variation; **no performance benefit is demonstrated** and none is claimed. Block interval is dominated by CometBFT's own commit timeout, and no arm entered a regime where Synchrony mattered.

## 11. Verifier / analysis / build audit
Verifier: both reported bugs fixed; 8 mock-RPC tests. Analysis: target / decision / app-bookkeeping / RPC-verified columns separated, `verification_status`, summary and 10 figures per run. Go: `go vet`, `go build`, `go test` PASS (38 Go tests, 0 failures; 11 Python tests) using a sandbox-only dependency substitute.
**go.sum NOT VERIFIED — ENVIRONMENT LIMITATION** (module proxy unreachable): run `scripts/finalize_deps.sh`. Docker build NOT VERIFIED. Go version pinned to the tested 1.24.13.

## 12. Acceptance matrix
| Test | Result |
|---|---|
| go test / vet / build | PASS (sandbox dependency graph) |
| Docker build | NOT VERIFIED — ENVIRONMENT LIMITATION |
| go.sum | NOT VERIFIED — ENVIRONMENT LIMITATION |
| 7-validator startup, genesis agreement | PASS (native) |
| Fixed / V1 / V3 arms | PASS (2 matched runs each; V1 run1 anomalous) |
| H→H+1 proof, all-validator agreement | PASS |
| Vote-extension, deterministic aggregation, invalid-evidence tests | PASS |
| Packet-loss injection / removal | PASS (native) |
| Throughput calibration | PASS (sandbox only) |
| Seeded workload | PASS |
| Restart, AppHash and Synchrony after restart | PASS |
| README | rewritten; reproduction commands for Docker NOT VERIFIED |

## 13. Remaining actions
1. `scripts/finalize_deps.sh` on a networked machine; commit go.sum. 2. Build the image and run `chaos.sh selftest` under Docker Desktop/WSL2. 3. Re-run calibration and ≥5 matched repeats per arm on the target host.
4. Decide how to treat HL\* scale-freeness and the degenerate Hvote before paper claims.
