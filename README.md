# EntropyChain: entropy-adaptive control for CometBFT

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.XXXXXXX.svg)](https://doi.org/10.5281/zenodo.XXXXXXX)
<!-- Replace XXXXXXX with the Zenodo record number after the first release is archived. -->

An adaptive control layer for a CometBFT (v1.0.1) application. It measures network uncertainty as a composite entropy score and adjusts the shared `ConsensusParams.Synchrony` values (MessageDelay, Precision) within hard bounds. Changes decided at height H take effect at H+1. Voting rules and the 2/3 quorum are untouched; no CometBFT fork is needed.

**Status (v1.0.0, Dec 2026):** the controller is implemented, unit-tested and independently re-computed; the fixed-load test platform is validated on a native 7-validator testbed. In 5 matched fixed/adaptive pairs we found **no statistically detectable overall performance difference**. This repository holds the code, raw results and scripts so every number in the paper can be audited.

This is the artifact for the paper *EntropyChain: Entropy-Adaptive Synchrony Control for CometBFT* (SmartCom 2027).

## Layout
| Path | Content |
|---|---|
| `app/` | Go controller (entropy components, adaptive weights, EWMA, hysteresis, dwell, sigmoid, update policy) and unit tests |
| `cmd/controlserver/` | control server (local web console) and tests |
| `main.go`, `chaos.sh`, `scripts/` | node binary, fault injector (iptables packet loss), experiment runner, traffic generator, analysis scripts |
| `tests/` | Python tests for the scripts |
| `experiments/canonical.env` | single source of truth for the pinned experiment constants |
| `results/` | every run directory (raw logs, `per_height.csv`, `validity.json`, manifests), `RUN_INVENTORY.txt`, `COMPARISON_5PAIRS.txt`, `UNIT_TESTS.txt`, and `results/README.md` (provenance map) |
| `m2_check.py`, `Compare.py`, `jitter_probe.py` | independent recomputation of the controller chain, paired comparison, timing probe |
| `docs/` | theory PDF v3, slides, presenter guide, `MODIFICATIONS.md` (changes made during this study) |
| `VALIDATION_REPORT.md` | current validation state (authoritative) |
| `docs/archive/` | earlier audit notes kept for provenance only (superseded by `VALIDATION_REPORT.md`) |
| `ENVIRONMENT.txt`, `results_CHECKSUMS.sha256` | software versions and SHA-256 of every file under `results/` |

## Requirements
- Linux or WSL2 (the validated platform). Fault injection needs `iptables`, `ss`, and passwordless `sudo` for `iptables` only.
- Go 1.24.13, CometBFT v1.0.1 (pinned in `go.mod` / `go.sum`).
- Python 3.12 with the packages in `requirements.txt`.

## Reproduce
```bash
go test -count=1 -race -cover ./app/... ./cmd/...        # 53 tests expected to pass
python3 -m pytest -q tests                               # Python tests for the scripts
go build -o /tmp/ec-node . && export EC_NODE_BIN=/tmp/ec-node
chmod +x *.sh scripts/*.sh scripts/*.py
# fault injection needs iptables and passwordless sudo for iptables only
scripts/run_experiment.sh fixed        m3_f2 --class research --seed 1 --tick-ms 20
scripts/run_experiment.sh adaptive_v3  m3_a2 --class research --seed 1 --tick-ms 20
rm -rf /tmp/ec-run-*                                      # /tmp fills up otherwise
python3 m2_check.py results/adaptive_v3/m3_a2/analysis/per_height.csv
python3 Compare.py results/fixed/m3_f2:results/adaptive_v3/m3_a2 results/fixed/m3_f3:results/adaptive_v3/m3_a6 \
  results/fixed/m3_f5:results/adaptive_v3/m3_a5 results/fixed/m3_f6:results/adaptive_v3/m3_a7 results/fixed/m3_f7:results/adaptive_v3/m3_a8
```
Scenario: 7 validators, 220 s: 100 TPS (0-100 s), 500 TPS plus 20% packet loss on validators 5 and 6 (100-150 s), 100 TPS (150-220 s). Validity rule V4: any missed scheduled slot invalidates the run. Failed runs are kept with their reasons in `results/RUN_INVENTORY.txt`.

### Verify the stored results
```bash
cd results
sha256sum -c ../results_CHECKSUMS.sha256
```
Every file under `results/` is listed. The checksums are computed on the files as stored in this repository (Unix line endings; see `.gitattributes`).

## What has and has not been verified
- **Verified (native testbed):** 7 real CometBFT v1.0.1 processes on one WSL2 host; `ConsensusParams.Synchrony` updates applied at H+1 on all validators; controller recomputation within 1e-6; restart/replay reconstruction.
- **Not verified:** the Docker runner and image build, `go mod verify` against the Go module proxy, and in-browser rendering of the control-server pages. Use the native path above to reproduce the reported results.
- Some metadata files under `results/` record absolute paths of the machines the runs were made on, exactly as written by the tools at run time.
- `go.mod` uses the placeholder module path `github.com/example/entropychain`; it does not affect building or testing.

## Experiments by milestone
| Milestone | Runs | Outcome |
|---|---|---|
| M0 theory-code audit | n/a | defaults match the theory PDF; gaps listed below |
| M1 baseline | `g1`-`g6`, `g11`-`g15` (before fix), `g21`-`g25` (after) | valid pilots 3/11 before, 5/5 after a spin-wait fix; V4 unchanged |
| M2 controller | unit tests, `m2_a2`, `m2_check.py`, fixed control `g21` | 53 tests pass (85% coverage of `app/`); recomputed Hc/Hs within 1e-6; fixed mode makes 0 updates |
| M3 matched pairs | fixed `m3_f2,f3,f5,f6,f7`; adaptive `m3_a2,a6,a5,a7,a8` | all 10 valid |
| Failed attempts (kept) | `m3_a3` (2 missed slots), `m3_f4`, `m3_a4` (/tmp full), `m3_f1`, `m3_a1` (setup error) | excluded from analysis, listed |
| M4 analysis | `results/COMPARISON_5PAIRS.txt` | no significant overall difference |

## Main result (adaptive minus fixed, 5 pairs, 95% CI)
| Metric | Difference | 95% CI |
|---|---|---|
| Blocks, whole run | 0.0 | [-3.0, +3.0] |
| Block interval, whole run (s) | +0.001 | [-0.020, +0.023] |
| TPS, whole run | +0.145 | [-0.044, +0.335] |
| TPS, stable phase | -0.37 | [-0.64, -0.10] |
| TPS, stress phase | -3.4 | [-11.6, +4.8] |
| TPS, recovery phase | +3.4 | [-2.8, +9.6] |
| Block interval, recovery (s) | -0.007 | [-0.017, +0.002] |
| Validator-reported latency (ms) | +4.8 | [-2.7, +12.2] |
| Round changes | 0 | zero in all 10 runs |

Only the stable-phase throughput interval excludes zero (the adaptive arm is slightly lower). With five pairs, treat all results as exploratory.

## Limitations (please read before citing)
- One machine (WSL2), 7 validators, one fault type, one workload shape; traffic is sent in 20 ms tick batches with the generator pinned to a core and GC disabled.
- n = 5 pairs; pairs 4 and 5 were added after seeing the first three; run order was not fully balanced.
- Latency is validator-reported consensus latency, not end-to-end.
- Zero round changes in every run, so the scenario may be too mild to separate the arms.
- Telemetry is authenticated self-report from validators; a proposer may omit valid observations.
- Known gaps: vote entropy is normalised by observed outcomes only; hysteresis/dwell rules not compared line by line with the theory; derivative term, v1 arm and scenarios B-E not tested; constants are prescribed, not tuned.
- The cause of the idle wake-up delay under WSL2 is unexplained; the fix is a workaround.

## Cite
Use the "Cite this repository" button on GitHub, or `CITATION.cff`. After archiving, cite the Zenodo DOI:

```bibtex
@software{entropychain_2026,
  author    = {Pandy, Shresh and Mudela, Priyansh and Jainson K, Magdiel and S, Deepikaa},
  title     = {{EntropyChain: Entropy-Adaptive Control for CometBFT}},
  year      = {2026},
  version   = {1.0.0},
  doi       = {10.5281/zenodo.XXXXXXX},
  url       = {https://github.com/ShreshPandy/EntropyChain}
}
```

## Authors and licence
Shresh Pandy, Priyansh Mudela, Magdiel Jainson K, and Deepikaa S, School of Computer Science and Engineering (SCOPE), Vellore Institute of Technology, Vellore, India. Licensed under the MIT License (see `LICENSE`).
