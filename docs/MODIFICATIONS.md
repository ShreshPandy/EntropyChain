# Changes made during this study (all backups kept as scripts/*.bak_*)
1. `scripts/traffic_generator.py`: scheduler diagnostics added (`deadline_wake_lateness_s`, `scheduler_decision_s`, `missed_deadline_events`).
2. Spin-wait before phase start (search for `spin-yield`): coarse sleep to T0-0.25 s, then yield loop until T0. Missed-slot accounting unchanged. Backup `traffic_generator.py.bak_before_hotwait`.
3. `import gc; gc.collect(); gc.freeze(); gc.disable()` after the imports. Backup `traffic_generator.py.bak_before_gc`.
4. `scripts/run_experiment.sh` line 124: generator launched under `taskset -c 11`; runner invoked as `taskset -c 0-10`. Backup `run_experiment.sh.bak_pin`.
5. All M3 runs use `--tick-ms 20` (small batches per 20 ms window).
6. Setup: `chmod +x` scripts; `iptables` plus a sudoers rule allowing only `iptables` without a password; `rm -rf /tmp/ec-run-*` after each run.
The validity criteria (V1-V4) were never relaxed.
