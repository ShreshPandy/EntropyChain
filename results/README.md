# results/ - provenance map (nothing here is a research finding about EntropyChain)

| path | what it is | status |
|---|---|---|
| `historical/` | earlier-implementation CSVs/logs, original supplied scripts | HISTORICAL, non-authoritative, schema differs; never pooled |
| `fixed|adaptive_v1|adaptive_v3/primary_run1`, `primary_run2`, `adaptive_v1/primary_run1_repeat`, `adaptive_v3/primary_run1_INTERRUPTED_partial` | earlier native-sandbox matched runs (manifest schema 1, produced before validity classification existed) | HISTORICAL PILOT (1 vCPU sandbox); excluded from aggregate analysis (schema < 2) |
| `fixed|adaptive_v1|adaptive_v3/api1` | one smoke run launched through the control-server API | SMOKE |
| `validation/smoke/<mode>/smoke1`, `smoke2` | 3-mode end-to-end smoke runs (30 s, 50 TPS, 10 s fault window) | SMOKE (orchestration evidence only, not comparisons) |
| `validation/lifecycle_run1` | live lifecycle test (fresh, restart, mismatch rejection, resume, second fresh chain) | evidence |
| `validation/restart_run1` | earlier live restart-under-load test | evidence |
| `validation/calibration_sandbox` | throughput calibration on the 1 vCPU sandbox | NOT representative of your host - repeat |
| `validation/test_outputs`, `validation/checks_latest.json` | recorded outputs of `scripts/run_all_checks.sh` | evidence |
Smoke/pilot data demonstrate that the machinery works. They are too short and too few to support any claim about performance.
