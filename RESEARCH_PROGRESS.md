# EntropyChain Research Progress

## Locked roadmap

- [x] M1 — Mechanism correctness
- [x] M2 / P0 — Experiment execution acceptance checks
- [ ] M3 / P1 — Formal experiments
- [ ] M4 — Research analysis
- [ ] P2 — Optional presentation polish

## Current phase: M3 / P1

### P1.1 — Audit existing records
- [x] Inspect canonical experiment configuration.
- [x] Inspect classifier fault-timing validity rule.
- [x] Inspect traffic generator and aggregation requirements.
- [x] Inspect existing throughput calibration reports.
- [x] Inspect metadata for seven primary-run records.
- [ ] Decide whether any old records can be used as formal replicates.
- [ ] Preserve historical records; do not relabel or overwrite them.

### P1.2 — Freeze formal protocol
- [ ] Confirm workload schedule and fault window.
- [ ] Confirm transaction size and maximum in-flight requests.
- [ ] Confirm seed and repetition policy.
- [ ] Confirm run acceptance and invalid-run handling.
- [ ] Record protocol before launching formal runs.

### P1.3 — Execute formal experiments
- [ ] fixed: at least five valid matched runs.
- [ ] adaptive_v1: at least five valid matched runs.
- [ ] adaptive_v3: at least five valid matched runs.
- [ ] Preserve every run, including invalid runs and their reasons.

### P1.4 — Validate research dataset
- [ ] Verify run class, schema, manifests, and validity records.
- [ ] Verify workload and genesis compatibility.
- [ ] Check fault application, packet drops, and final firewall cleanup.
- [ ] Confirm the aggregation script includes only eligible runs.

### M3 exit gate
- [ ] At least five valid matched runs per mode.
- [ ] No unresolved protocol mismatch.
- [ ] All formal records retained and auditable.

## M4 — Research analysis
- [ ] Aggregate only eligible research runs.
- [ ] Calculate per-run metrics and across-run statistics.
- [ ] Generate reproducible plots.
- [ ] Document findings, uncertainty, and limitations.
- [ ] Make no superiority claim unsupported by the experiments.

## Completed validation evidence
- M2 software checks: all nine checks passed.
- Focused classifier/aggregation tests: 20 passed.
- Final P0 smoke: accepted; seven validators; Tier 1 verifier PASS;
  500/500 HTTP 200; zero client-side skips/errors; fault observed on
  validators 5 and 6; final firewall state clean.
- Smoke evidence is not formal research data.

## Protocol notes
- Canonical testbed: seven validators; CometBFT v1.0.1; Go 1.24.13.
- Initial MessageDelay: 1000 ms; initial Precision: 500 ms.
- Fault model: 20% random TCP packet loss on validators 5 and 6.
- Existing primary-run workload: 0-100 s at 100 TPS,
  100-150 s at 500 TPS, and 150-220 s at 100 TPS.
- Existing primary-run transaction size: 250 bytes.
- Existing primary-run max in-flight: 200.
- Calibration measured 600 TPS as sustainable in its calibration environment;
  800 TPS failed its sustainability criteria.
- Final protocol is not frozen until P1.2 is completed.
