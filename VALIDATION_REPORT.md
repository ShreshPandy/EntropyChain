# VALIDATION REPORT — EntropyChain research application

Authoring environment: Linux sandbox, 1 vCPU, Go 1.24.13, Python 3.12.3, **no Docker, no PowerShell, no module-proxy access**. All live evidence is from the **native 7-validator testbed** (7 real CometBFT v1.0.1 processes on localhost). Anything that needs Docker/Windows is **NOT VERIFIED** and listed with the exact command to run.
Inputs: the uploaded archive `EntropyChain_CometBFT.zip` (flat layout, duplicated copies at root and `app/`, newer `go.mod`/`go.sum`, `run_docker_experiment.ps1`). Its Go sources were byte-identical to the previous pass; its `go.mod`/`go.sum` were adopted.

## 1. Defects found, root causes, fixes
| # | defect | root cause | fix (files) |
|---|---|---|---|
| D1 | `panic: block.AppHash does not match AppHash after replay` at height 2 | **Reproduced live** with the identical hashes from your log (replay got `1C6DE8…`, chain had `D01EF7…`): a database created under `adaptive_v3` was replayed under `fixed`. The app keeps no persistent state, CometBFT replays all blocks, and the AppHash legitimately commits to controller state that depends on the mode (v3 records a pending Synchrony decision at height 1; fixed never does). Same-mode replay is deterministic (7 validators restarted from height ~25 and continued). This is a dirty-database + changed-configuration failure, **not** a replay nondeterminism bug. | `app/lifecycle.go`, `main.go`: marker file `entropychain_chain_meta.json`; resume with a different mode/config/genesis/app version is **refused with exit 3 and an explicit message**; unmarked pre-existing databases refused unless `-adopt-existing-db`. Fresh experiments always use a new home. Tests: `app/lifecycle_test.go` (incl. a test that documents the root cause), `scripts/lifecycle_test.sh` (live). |
| D2 | The PowerShell runner reused `./testnet` with `--force-recreate` under a different mode | caused D1 | `scripts/run_docker_experiment.ps1` rewritten: new `testnets\<mode>_<run>` per run, refuses existing dirs/containers/results, `finally` stops only its own compose project. |
| D3 | In the supplied PowerShell runner the fault scheduler was started **after** the synchronous traffic generator returned, so the fault window could never overlap the workload; the script also had no verification, collection or cleanup | orchestration order | same rewrite: tracked scheduler job started *before* traffic against the same T0; verification, collection, manifest, classification, status stages. **NOT VERIFIED (no Docker/PowerShell here).** |
| D4 | Fresh-testnet creation depended on the upstream `cometbft/cometbft` image | external image availability | `entropychain-node -init-home` creates keys/config/genesis in-process (`main.go`); `setup_testnet.sh` uses the project image; refuses existing dirs. |
| D5 | Native fault injector matched only the validator's *listen* port, so a validator that had dialled all its peers (v6 in 3 of 6 earlier smoke runs) was **not impaired** | found by checking per-validator dropped-packet counters in my own smoke evidence | `chaos.sh` (ports of the validator's established P2P sockets found via `ss`), `classify_run.py` requires drops on **each** of validators 5 and 6. Docker mode (container port 26656 on every packet) was unaffected. The 3 earlier smoke runs affected are re-classified INVALID and kept. |
| D6 | Fault evidence in `validity` could be satisfied by the injector self-test lines | self-test wrote to the same log | self-test has its own log; classifier reads only events after the `SCHEDULE` record and checks actual apply/remove times against T0 (±3 s). |
| D7 | UTF-8 BOM/CRLF in uploaded `genesis_tool.py` (BOM breaks the shebang) and platform-default file encodings | Windows editing | BOM removed, explicit `encoding="utf-8"` adopted. |
| D8 | Stale-state / overwrite risks in runners | none of the runners refused existing run dirs | `run_experiment.sh`/PowerShell refuse existing run ids and run homes; results never overwritten. |
| D9 | Duplicate flat copies (root + `app/`) in the upload | manual extraction | single canonical layout (`app/`, `scripts/`, `cmd/`, `experiments/`, `tests/`). |
Carried over (not defects of the code): HL\* scale-free behaviour, structurally-zero Hvote_conf, v1 constants as interpretations, update safeguards (10 ms / 50 ms / 1 height), self-reported telemetry, proposer omission, 1.2 s block interval dominated by CometBFT's own timing. None of the formulas was changed.

## 2. What was built
Control server (`cmd/controlserver`, Go stdlib, loopback-only, allowlisted operations, strict input validation, no CDN) with 5 pages (Dashboard, Run, Progress, Results with 7 SVG charts + CSV downloads + across-run analysis, Diagnostics). Shared canonical config (`experiments/canonical.env`) feeds Go (consistency test), scripts and the UI defaults. Runner: status stages, readiness gate on all 7 validators, per-validator mode check, single experiment clock, fault preflight, cleanup trap, atomic manifest, predeclared validity criteria V1–V6 (`classify_run.py`). Analysis: `aggregate_runs.py` (unit = run, class separation, protocol matching, t-CI, Hedges g, permutation test, n<5 ⇒ INCONCLUSIVE). Collector: unique/duplicate committed tx counts.

## 3. Tests actually executed (this environment)
| check | result | evidence |
|---|---|---|
| `gofmt`, `go vet ./...`, `go build ./...` | PASS | `results/validation/checks_latest.json`, `test_outputs/` |
| `go test ./...` | **PASS — 50 tests, 0 failures** (43 app incl. 5 lifecycle, 7 control-server) | same |
| Python tests (`python3 -m unittest discover -s tests`) | **PASS — 24 tests** (verifier mock-RPC, traffic generator, classifier, aggregation, collector decoding) | same |
| consistency check | PASS | same |
| `go mod verify` | **NOT VERIFIED** — builds used substituted module sources (no proxy). Your `go.sum`: 93 module-zip hashes of modules present in the sandbox cache matched it with 0 mismatches (partial cross-check only). Run `bash scripts/finalize_deps.sh`. | |
| docker compose config / image build | **NOT RUN** — no Docker. `TESTNET_DIR=./testnets/x docker compose config -q` ; `docker build -t entropychain-node:local .` | |
| Live lifecycle (`scripts/lifecycle_test.sh`, `results/validation/lifecycle_run1/`) | **PASS 7/7**: fresh 7-validator chain; single-validator restart + catch-up; identical controller digest + effective Synchrony on all 7; independent H→H+1 verifier; **mode-mismatch start rejected by all 7 (exit 3, explicit message, no AppHash panic)**; resume with original mode continues; a second fresh chain has a different genesis hash and starts at height ~1 | |
| 3-mode end-to-end smoke (`results/validation/smoke/<mode>/smoke3`, 30 s, 50 TPS, fault T0+10…20 s, seed 11) | **fixed / adaptive_v1 / adaptive_v3 all VALID**: 7 validators ready, mode verified on each, 1500/1500 requests accepted, verifier PASS (0 / 7 / 18 updates, every one checked H vs H+1 on all 7), fault applied at T0+10.2–10.4 s and removed at T0+20.3 s, **both validators dropped ≥1,673 packets**, chain heights 4→51 | |
| API-launched run through the control server (`adaptive_v3/api1`) incl. concurrent-start refusal (HTTP 409), preflight, validation, status, downloads, traversal (404), cross-origin POST (403) | PASS | |
| Failure presentation: runner with a missing binary | exits 1, `status.json` = `failed` at `validating_config` with the reason; re-using a run id exits 2 | |
| Browser rendering of the frontend | **NOT VERIFIED** — `app.js` passes `node --check` and every endpoint was exercised with curl, but no browser was available. | |

Earlier native matched runs (`results/{fixed,adaptive_v1,adaptive_v3}/primary_run*`) are HISTORICAL PILOT data (schema 1): kept, excluded from aggregation.

## 4. Acceptance gates
| gate | status |
|---|---|
| 1 build/dependency reproducibility | **PARTIAL** — Go 1.24.13 / CometBFT v1.0.1 / api v1.0.0 pinned, `go.sum` committed (researcher-generated), pinned `requirements.txt`; `go mod verify` and Docker build NOT VERIFIED |
| 2 consensus correctness | **PASS (native)** — real Synchrony updates, H→H+1 verified on all 7 for every update in the smoke and lifecycle runs; unit tests for evidence forgery/ordering/determinism |
| 3 lifecycle correctness | **PASS (native)** — see D1 evidence; Docker lifecycle NOT VERIFIED |
| 4 experiment integrity | **PASS (native)** for synchronisation, fault verification, seeded workload, metadata; Docker runner NOT VERIFIED |
| 5 results integrity | **PASS** — independent RPC verification, schema/validity classification, no pooling across classes/protocols; no research result produced |
| 6 frontend integrity | **PARTIAL** — backend/API tested; in-browser rendering NOT VERIFIED; Docker runner not drivable from the UI (native only) |
| 7 package integrity | see final ZIP inspection in the delivery message |

## 5. Is the AppHash/replay failure resolved?
Yes for the diagnosed cause: reproduced, root-caused, and now (a) prevented from happening silently (guard refuses a mismatched resume with a clear error; verified live on all 7 validators) and (b) avoided by construction (every fresh experiment gets a new home; runners refuse stale state). Same-mode restart/replay is verified live (AppHash identical on every compared height, controller digests identical). Not shown: behaviour of the Docker image (not buildable here).

## 6. Remaining limitations / actions for the researcher
1. `bash scripts/finalize_deps.sh`; `docker build`; `docker compose config`; run `scripts/run_docker_experiment.ps1` for a smoke run in each mode — these are the open Docker gates.
2. Calibrate throughput on the target host (sandbox calibration is not representative) and then run ≥5 matched repeats per mode as `--class research`; analysis via `scripts/aggregate_runs.py`.
3. Scientific questions (not engineering defects) remain open: HL\* scale-free, Hvote degenerate, block interval dominated by CometBFT commit timing, self-reported telemetry, proposer omission. **No performance claim is supported by anything in this repository.**
