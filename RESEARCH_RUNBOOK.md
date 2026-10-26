# EntropyChain research runbook

Platform tags: **[PS]** Windows PowerShell + Docker Desktop (WSL2 backend) · **[LX]** Linux / WSL2 shell, native testbed (needs root/NET_ADMIN for iptables).
Nothing below deletes old state. A *fresh experiment* always creates a new directory; a *resume* reuses the original configuration only.

## 1. One-time setup
**[LX/PS]** Install Go 1.24.13, Python 3.12, and (for Docker runs) Docker Desktop.
```bash
bash scripts/finalize_deps.sh            # [LX] go mod tidy/verify/vet/test/build on a networked machine -> commit go.mod/go.sum
pip install -r requirements.txt
go build -o entropychain-node . && go build -o entropychain-ui ./cmd/controlserver     # [LX]
bash scripts/run_all_checks.sh           # writes results/validation/checks_latest.json (what the Diagnostics page shows)
```
```powershell
python -m pip install -r requirements.txt                     # [PS]
docker build -t entropychain-node:local .                      # [PS]  (needs go.sum)
$env:TESTNET_DIR="$PWD\testnets\x"; docker compose config -q   # [PS] validates compose
```

## 2. Frontend
```bash
export EC_NODE_BIN=$PWD/entropychain-node        # [LX]
./entropychain-ui -repo . -addr 127.0.0.1:8080   # open http://127.0.0.1:8080
```
Use **Run experiment** → *Validate configuration* → *Run preflight checks* → *Start experiment*; watch **Progress**; inspect **Results**; check **Verification & diagnostics**. The console drives the native runner; for Docker use section 3b.

## 3. Running experiments (one mode per run; identical settings across modes)
**3a [LX] native**
```bash
export EC_NODE_BIN=$PWD/entropychain-node
bash scripts/run_experiment.sh fixed       pilot-01 --class pilot --seed 1
bash scripts/run_experiment.sh adaptive_v1 pilot-01 --class pilot --seed 1
bash scripts/run_experiment.sh adaptive_v3 pilot-01 --class pilot --seed 1
```
**3b [PS] Docker**
```powershell
.\scripts\run_docker_experiment.ps1 -Mode fixed       -RunId pilot-01 -Class pilot -Seed 1
.\scripts\run_docker_experiment.ps1 -Mode adaptive_v1 -RunId pilot-01 -Class pilot -Seed 1
.\scripts\run_docker_experiment.ps1 -Mode adaptive_v3 -RunId pilot-01 -Class pilot -Seed 1
```
Output: `results/<mode>/<run_id>/{status.json, manifest.json, validity.json, raw/, logs/, analysis/per_height.csv, verification/}`. Existing run ids are refused.
Classes: `smoke` (orchestration check), `pilot` (calibration), `research` (the campaign: use ≥5 matched repeats per mode, ideally randomised order, identical seeds per repeat across modes). Classes are never pooled.
**Calibrate first** on the target host: `bash scripts/calibrate_throughput.sh "100 200 300 400 500 600" 30` and choose the stress rate from `calibration_report.json`; use the same value for every arm.

## 4. Independent verification
```bash
python3 scripts/verify_tier1.py --from-height 1 --report v.json --csv-out rpc.csv      # adaptive: every update, H vs H+1 on all 7 validators
python3 scripts/verify_tier1.py --expect-none                                          # fixed: zero updates required
python3 scripts/classify_run.py results/<mode>/<run_id>                                # predeclared validity criteria V1-V6
```
Exit code ≠ 0 on any missing/conflicting evidence.

## 5. Analysis and export
```bash
python3 scripts/aggregate_runs.py --results results --class research     # per-run metrics first; unit = run; n<5 => INCONCLUSIVE
python3 scripts/analyze_and_plot.py compare --csv fixed=.../per_height.csv --csv adaptive_v3=.../per_height.csv --outdir figs --fault-window 100 150
```
CSVs/JSON are downloadable from the Results page (allowlisted files only) or directly from `results/`.

## 6. Restart, resume, fresh experiment
```bash
bash scripts/lifecycle_test.sh                 # [LX] live: fresh chain, single-validator restart+catch-up, mismatch rejection, resume, second fresh chain
bash scripts/restart_test.sh                   # [LX] restart during load
```
* **Restart one validator**: restart it with the *same* mode/config (`scripts/native_testnet.sh startnode <i> <mode>` / `docker restart entropychain-validator-<i>`).
* **Changing mode requires a NEW chain**. A different mode on an existing database is refused with exit code 3 ("REFUSING to resume this database …").
* **Fresh experiment**: just start another run (new run id); never reuse `testnets/*` or `/tmp/ec-run-*` homes.

## 7. Backup / stop / cleanup
* Back up results: `tar czf results-backup-$(date -u +%Y%m%dT%H%M%SZ).tgz results/` (or `Compress-Archive results results-backup.zip`).
* Stop a run: Stop button / `kill -TERM -<runner pgid>`; the runner's EXIT trap removes the iptables rules and stops only its own validators (Docker: `finally` block runs `docker compose -p ec-<run> down`).
* Manual cleanup of a stale Docker testbed (only EntropyChain containers): `docker rm -f $(docker ps -aq --filter name=entropychain-validator)`; leftover fault rules: `./chaos.sh remove` (native) — verify with `./chaos.sh status`.

## 8. Troubleshooting
| symptom | cause / action |
|---|---|
| `panic: block.AppHash does not match AppHash after replay` | database reused under a different mode/config/binary. Use the lifecycle guard output; create a fresh experiment. |
| `REFUSING … no entropychain_chain_meta.json` | unmarked old database; start fresh (or `-adopt-existing-db` only if you are certain). |
| `go.sum` missing / docker build fails on modules | run `scripts/finalize_deps.sh` on a networked machine and commit. |
| run marked INVALID V3 | fault not applied/removed or no packets dropped; check `logs/chaos_events.log`, NET_ADMIN, iptables. |
| run marked INVALID V4 | HTTP failures / client skips; workload too high for the host → recalibrate. |
| preflight "validators already running" | stale processes/containers from an earlier run; stop them yourself. |
| `no module` / import errors in Python | `pip install -r requirements.txt`. |
