import json, socket, subprocess, sys, time
d = sys.argv[1]
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
mock = ('from aiohttp import web\nasync def h(r): return web.json_response({"result": {"code": 0}})\n'
        'app = web.Application(); app.router.add_get("/broadcast_tx_async", h)\n'
        f'web.run_app(app, host="127.0.0.1", port={port}, print=None)\n')
srv = subprocess.Popen([sys.executable, "-c", mock], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(2)
stall = subprocess.Popen([sys.executable, d + "/../stall_logger.py", "130", d + "/stalls.csv"]) if False else None
try:
    for i in range(1, 9):
        w0 = time.time(); m = time.monotonic(); w1 = time.time(); w = (w0 + w1) / 2
        t0 = int(w) + 13; t0m = m + (t0 - w)
        subprocess.run([sys.executable, "scripts/traffic_generator.py", "--rpc-hosts", f"127.0.0.1:{port}",
                        "--start-epoch", str(t0), "--start-mono", f"{t0m:.6f}", "--phases", "0:3:100,3:6:500",
                        "--tick-ms", "50", "--seed", "1", "--max-in-flight", "200",
                        "--log-csv", f"{d}/r{i}.csv", "--manifest-out", f"{d}/r{i}.json"],
                       stdout=open(f"{d}/r{i}.out", "w"), stderr=subprocess.STDOUT)
        m_ = json.load(open(f"{d}/r{i}.json")); s = m_["stats"]; g = m_["phase_entry_diagnostics"]
        print(f"run{i}: mode={m_['schedule_mode']}/{m_['tick_ms']:g}ms sched={s['scheduled_slots']} att={s['attempted']} "
              f"missed={s['missed_schedule_slots']} by_phase={[p['missed_slots'] for p in m_['missed_slots_by_phase']]} "
              f"[entry:{s['missed_at_phase_entry']} deadline:{s['missed_at_deadline_check']} sem:{s['missed_after_semaphore_wait']}] "
              f"skips={s['skipped_max_in_flight']} peak={m_['peak_in_flight']} "
              f"entry_late_ms={[round(x['entry_monotonic_lateness_s']*1000,1) for x in g]} "
              f"first_check_ms={[round((x['entry_to_first_check_s'] or 0)*1000,1) for x in g]}", flush=True)
finally:
    srv.terminate()
