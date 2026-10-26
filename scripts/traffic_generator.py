#!/usr/bin/env python3
"""traffic_generator.py - seeded, bounded, schedule-driven workload for EntropyChain.

Sends synthetic txs to CometBFT `/broadcast_tx_async`, round-robin over the
validators, following a phase schedule (default 100 -> 500 -> 100 TPS over
0-100 / 100-150 / 150-220 s; override with --phases, e.g. for the calibrated
stress rate). The payload of tx #n depends ONLY on (--seed, n, --tx-size-bytes)
so every arm (fixed / adaptive_v1 / adaptive_v3) receives byte-identical
transactions in identical order.

  --seed          integer seed (required for authoritative runs; default 1)
  --max-in-flight hard bound on concurrent requests. When the bound is reached
                  the send is NOT queued: it is counted and logged as a
                  client-side skip (ok=0, http_status=-2) so the generator can
                  never grow without bound or become the overload source.
Hosts may be written as host:port or http://host:port.

This CSV records CLIENT-side attempts/latency only. On-chain results come from
analyze_and_plot.py.
"""
import argparse, asyncio, csv, hashlib, itertools, json, math, os, sys, time
import gc; gc.collect(); gc.freeze(); gc.disable()

DEFAULT_PHASES = [(0, 100, 100), (100, 150, 500), (150, 220, 100)]
CSV_FIELDS = ["t_send_epoch", "nonce", "phase_index", "phase_tps_target", "rpc_host", "ok", "http_status", "request_latency_s", "skipped_max_in_flight", "t_due_epoch", "schedule_lag_s", "actual_minus_due_s", "t_send_monotonic", "t_due_monotonic", "monotonic_send_lag_s"]


def normalize_host(h: str) -> str:
    h = h.strip().rstrip("/")
    if not h:
        raise ValueError("empty host")
    if h.startswith("https://") or h.startswith("http://"):
        scheme, rest = h.split("://", 1)
        h = rest
        scheme = scheme + "://"
    else:
        scheme = "http://"
    if "://" in h:
        raise ValueError(f"malformed host {h!r}")
    return scheme + h


def make_tx_hex(seed: int, nonce: int, size_bytes: int) -> str:
    head = f"ec:{seed}:{nonce}:".encode()
    body = hashlib.shake_256(head).digest(max(0, size_bytes - len(head)))
    return (head + body).hex()


def schedule_lag_s(due_epoch: float, actual_epoch: float) -> float:
    """Return submission lateness relative to its intended wall-clock time."""
    return max(0.0, actual_epoch - due_epoch)


def first_unexpired_slot(
    phase_start_epoch: float,
    phase_end_epoch: float,
    target_tps: int,
    now_epoch: float,
) -> int:
    """Return the first slot not yet expired within a fixed wall-clock phase.

    Slot times are phase_start_epoch + k / target_tps. The phase end is
    exclusive, and the result is capped at the total number of phase slots.
    """
    if target_tps <= 0:
        raise ValueError("target_tps must be positive")
    if phase_end_epoch <= phase_start_epoch:
        raise ValueError("phase_end_epoch must be after phase_start_epoch")

    duration = phase_end_epoch - phase_start_epoch
    slots_exact = duration * target_tps
    total_slots = round(slots_exact)

    # Absolute Unix timestamps lose precision when subtracted. Scale the
    # integer-slot tolerance to the representational precision of the endpoints.
    precision_tolerance = max(
        1e-9,
        (math.ulp(phase_start_epoch) + math.ulp(phase_end_epoch))
        * target_tps * 1.1,
    )
    if not math.isclose(
        slots_exact, total_slots, rel_tol=0.0, abs_tol=precision_tolerance
    ):
        raise ValueError("phase duration * target_tps must be an integer")

    elapsed = max(0.0, now_epoch - phase_start_epoch)
    first = int(math.ceil(elapsed * target_tps - 1e-9))
    return min(total_slots, max(0, first))


def summarize_schedule_lag(values):
    """Summarize nonnegative schedule-lag observations."""
    values = sorted(float(value) for value in values)
    if not values:
        return {
            "count": 0, "mean_s": None, "median_s": None,
            "p95_s": None, "p99_s": None, "max_s": None,
        }

    def percentile(q):
        position = (len(values) - 1) * q
        lower = int(position)
        upper = min(lower + 1, len(values) - 1)
        return values[lower] + (values[upper] - values[lower]) * (position - lower)

    return {
        "count": len(values),
        "mean_s": sum(values) / len(values),
        "median_s": percentile(0.50),
        "p95_s": percentile(0.95),
        "p99_s": percentile(0.99),
        "max_s": values[-1],
    }


def parse_phases(s: str):
    out = []
    for chunk in s.split(","):
        a, b, t = chunk.split(":")
        a, b, t = float(a), float(b), int(t)
        if not (0 <= a < b) or t <= 0:
            raise argparse.ArgumentTypeError(f"bad phase {chunk!r}")
        out.append((a, b, t))
    return out


async def run(args):
    import aiohttp

    hosts = [
        normalize_host(h)
        for h in args.rpc_hosts.split(",")
        if h.strip()
    ]

    if not hosts:
        raise ValueError("At least one RPC host is required")

    phases = args.phases or DEFAULT_PHASES
    t0 = args.start_epoch

    # Opt-in tick schedule: refuse to start unless every phase is an exact whole number of ticks
    # and every tick carries a whole number of slots (so strict slot accounting stays exact).
    tick_s = float(getattr(args, "tick_ms", 0.0) or 0.0) / 1000.0
    if tick_s > 0:
        for _a, _b, _tps in phases:
            per_tick, n_ticks = _tps * tick_s, (_b - _a) / tick_s
            if round(per_tick) < 1 or abs(per_tick - round(per_tick)) > 1e-9 or abs(n_ticks - round(n_ticks)) > 1e-6:
                raise ValueError(
                    f"--tick-ms {tick_s*1000:g} does not divide phase {_a}:{_b}:{_tps} into whole ticks of whole slots "
                    f"({per_tick:g} slots/tick, {n_ticks:g} ticks)")

    sem = asyncio.Semaphore(args.max_in_flight)

    os.makedirs(os.path.dirname(args.log_csv) or ".", exist_ok=True)
    error_log_path = os.path.splitext(args.log_csv)[0] + "_errors.jsonl"
    error_records = []  # buffered in memory; written once after all requests finish (no file I/O on the scheduling path)
    stats = {
        "attempted": 0,
        "http_200": 0,
        "http_other": 0,
        "errors": 0,
        "skipped_max_in_flight": 0,
        "missed_schedule_slots": 0,
        "scheduled_slots": sum(
            round((b - a) * tps)
            for a, b, tps in phases
        ),
        "missed_at_phase_entry": 0,
        "missed_at_deadline_check": 0,
        "missed_after_semaphore_wait": 0,
    }

    missed_slots_by_phase = []
    phase_entry_diagnostics = []
    tick_release_late = []
    tick_burst_s = []
    deadline_wake_lateness_s = []
    scheduler_decision_s = []
    missed_deadline_events = []
    peak_in_flight = 0
    in_flight = 0
    rows = []

    cyc = itertools.cycle(hosts)
    nonce = 0

    async def one(session, host, n, pidx, tps, tx, due, due_monotonic):
        nonlocal in_flight

        m0 = time.monotonic()
        t_send = time.time()
        lag = schedule_lag_s(due, t_send)
        monotonic_lag = max(0.0, m0 - due_monotonic)

        
        try:
            async with session.get(
                f"{host}/broadcast_tx_async",
                params={"tx": "0x" + tx},
                timeout=aiohttp.ClientTimeout(total=args.timeout_s),
            ) as response:
                status = response.status
                body = await response.text()
                ok = status == 200

                if not ok:
                    diagnostic = {
                        "timestamp_epoch": time.time(),
                        "nonce": n,
                        "phase_index": pidx,
                        "host": host,
                        "http_status": status,
                        "response_body": body[:2000],
                    }
                    error_records.append(diagnostic)

        except Exception as exc:
            status = -1
            ok = False

            diagnostic = {
                "timestamp_epoch": time.time(),
                "nonce": n,
                "phase_index": pidx,
                "host": host,
                "http_status": -1,
                "exception_type": type(exc).__name__,
                "exception_message": str(exc)[:2000],
            }
            error_records.append(diagnostic)


        finally:
            in_flight -= 1
            sem.release()

        if ok:
            stats["http_200"] += 1
        elif status == -1:
            stats["errors"] += 1
        else:
            stats["http_other"] += 1

        rows.append([
            f"{t_send:.6f}",
            n,
            pidx,
            tps,
            host,
            int(ok),
            status,
            f"{time.monotonic() - m0:.4f}",
            0,
            f"{due:.6f}",
            f"{lag:.6f}",
            f"{t_send - due:.6f}",
            f"{m0:.6f}",
            f"{due_monotonic:.6f}",
            f"{monotonic_lag:.6f}",
        ])

    # Capture the relationship between the external Unix-epoch schedule
    # and the monotonic clock once. The controller and fault scheduler
    # continue to use the original shared Unix-epoch T0.
    started = time.time()
    started_monotonic = time.monotonic()

    local_t0_monotonic = started_monotonic + (t0 - started)
    shared_t0_monotonic = getattr(args, "start_mono", None)
    if shared_t0_monotonic is not None:
        # Shared monotonic T0 from the runner (same instant as t0, taken once).
        t0_monotonic = shared_t0_monotonic
        t0_source = "runner"
    else:
        t0_monotonic = local_t0_monotonic
        t0_source = "local"
    # How far the runner's monotonic T0 differs from this process's own wall->monotonic mapping.
    # ~0 means no wall-clock step between the runner's mapping and this process starting.
    t0_mapping_skew_s = t0_monotonic - local_t0_monotonic

    print(
        ">> startup_diagnostic "
        f"event=before_session "
        f"wall={started:.6f} "
        f"monotonic={started_monotonic:.6f} "
        f"t0_epoch={t0:.6f} "
        f"t0_monotonic={t0_monotonic:.6f} "
        f"t0_source={t0_source} "
        f"t0_mapping_skew_s={t0_mapping_skew_s:.6f}",
        flush=True,
    )

    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=0)
    ) as session:

        print(
            ">> startup_diagnostic "
            f"event=after_session "
            f"wall={time.time():.6f} "
            f"monotonic={time.monotonic():.6f}",
            flush=True,
        )

        pending = set()

        for pidx, (a, b, tps) in enumerate(phases):

            phase_start = t0 + a
            phase_end = t0 + b

            phase_start_monotonic = t0_monotonic + a
            phase_end_monotonic = t0_monotonic + b

            interval = 1.0 / tps
            total_slots = round((b - a) * tps)

            # All scheduling decisions use monotonic time.
            # Epoch time remains the source for external timestamps
            # and CSV records.
            before_wait_wall = time.time()
            before_wait_monotonic = time.monotonic()

            wait = (
                phase_start_monotonic
                - before_wait_monotonic
            )

            print(
                ">> startup_diagnostic "
                f"event=before_phase_wait "
                f"phase={pidx} "
                f"wall={before_wait_wall:.6f} "
                f"monotonic={before_wait_monotonic:.6f} "
                f"phase_start_epoch={phase_start:.6f} "
                f"wait_s={max(0.0, wait):.6f}",
                flush=True,
            )

            if wait > 0:
                # Coarse sleep, then spin-yield so the process is hot at T0.
                # Strict missed-slot accounting is unchanged.
                await asyncio.sleep(max(0.0, wait - 0.25))
                while time.monotonic() < phase_start_monotonic:
                    await asyncio.sleep(0)

            entry_wall = time.time()
            entry_monotonic = time.monotonic()

            entry_elapsed = max(
                0.0,
                entry_monotonic - phase_start_monotonic,
            )

            print(
                ">> startup_diagnostic "
                f"event=after_phase_wait "
                f"phase={pidx} "
                f"wall={entry_wall:.6f} "
                f"monotonic={entry_monotonic:.6f} "
                f"wall_lateness_s={entry_wall - phase_start:.6f} "
                f"monotonic_lateness_s="
                f"{entry_monotonic - phase_start_monotonic:.6f}",
                flush=True,
            )

            # A slot is assigned to its interval. If execution resumes
            # partway through a slot, that slot remains eligible.
            k = min(
                total_slots,
                max(
                    0,
                    int(math.floor(entry_elapsed * tps + 1e-9)),
                ),
            )

            print(
                f">> phase {pidx} "
                f"+{a}s..+{b}s target_tps={tps}",
                flush=True,
            )

            print(
                ">> phase_entry_diagnostic "
                f"phase={pidx} "
                f"phase_start={phase_start:.6f} "
                f"phase_end={phase_end:.6f} "
                f"entry_now={entry_wall:.6f} "
                f"entry_elapsed_monotonic={entry_elapsed:.6f} "
                f"target_tps={tps} "
                f"calculated_k={k} "
                f"total_slots={total_slots}",
                flush=True,
            )

            if tick_s:
                # ---- tick schedule (opt-in): strict per-slot accounting at tick granularity ----
                n_tick = round(tps * tick_s)
                total_ticks = total_slots // n_tick
                j = min(total_ticks, max(0, int(math.floor(entry_elapsed / tick_s + 1e-9))))
                missed_this_phase = j * n_tick
                if j:
                    stats["missed_schedule_slots"] += missed_this_phase
                    stats["missed_at_phase_entry"] += missed_this_phase
                    nonce += missed_this_phase
                    for _ in range(missed_this_phase):
                        next(cyc)
                first_check_gap_s = None
                while j < total_ticks:
                    due = phase_start + j * tick_s
                    due_monotonic = phase_start_monotonic + j * tick_s
                    now_monotonic = time.monotonic()
                    if first_check_gap_s is None:
                        first_check_gap_s = now_monotonic - entry_monotonic
                    if now_monotonic < due_monotonic:
                        await asyncio.sleep(due_monotonic - now_monotonic)
                    now_monotonic = time.monotonic()
                    if now_monotonic >= phase_end_monotonic:
                        next_j = total_ticks
                    else:
                        next_j = max(j, int(math.floor((now_monotonic - phase_start_monotonic) / tick_s + 1e-9)))
                    if next_j > j:
                        # whole ticks expired while the scheduler was asleep or delayed
                        missed = (next_j - j) * n_tick
                        stats["missed_schedule_slots"] += missed
                        stats["missed_at_deadline_check"] += missed
                        missed_this_phase += missed
                        nonce += missed
                        for _ in range(missed):
                            next(cyc)
                        j = next_j
                        continue
                    tick_release_late.append(max(0.0, now_monotonic - due_monotonic))
                    window_end = due_monotonic + tick_s
                    for i in range(n_tick):
                        if time.monotonic() >= window_end:
                            # the tick window closed mid-burst: every unsent slot of this tick is missed
                            rem = n_tick - i
                            stats["missed_schedule_slots"] += rem
                            stats["missed_at_deadline_check"] += rem
                            missed_this_phase += rem
                            nonce += rem
                            for _ in range(rem):
                                next(cyc)
                            break
                        host = next(cyc)
                        tx = make_tx_hex(args.seed, nonce, args.tx_size_bytes)
                        stats["attempted"] += 1
                        if in_flight >= args.max_in_flight:
                            stats["skipped_max_in_flight"] += 1
                            actual = time.time()
                            lag = schedule_lag_s(due, actual)
                            skipped_monotonic = time.monotonic()
                            rows.append([
                                f"{actual:.6f}", nonce, pidx, tps, host, 0, -2, "0", 1,
                                f"{due:.6f}", f"{lag:.6f}", f"{actual - due:.6f}",
                                f"{skipped_monotonic:.6f}", f"{due_monotonic:.6f}",
                                f"{max(0.0, skipped_monotonic - due_monotonic):.6f}",
                            ])
                        else:
                            await sem.acquire()
                            if time.monotonic() >= window_end:
                                sem.release()
                                stats["attempted"] -= 1
                                stats["missed_schedule_slots"] += 1
                                stats["missed_after_semaphore_wait"] += 1
                                missed_this_phase += 1
                                nonce += 1
                                continue
                            in_flight += 1
                            peak_in_flight = max(peak_in_flight, in_flight)
                            task = asyncio.create_task(one(session, host, nonce, pidx, tps, tx, due, due_monotonic))
                            pending.add(task)
                            task.add_done_callback(pending.discard)
                        nonce += 1
                    tick_burst_s.append(time.monotonic() - now_monotonic)
                    j += 1
                phase_entry_diagnostics.append({
                    "phase_index": pidx,
                    "entry_monotonic_lateness_s": entry_monotonic - phase_start_monotonic,
                    "entry_to_first_check_s": first_check_gap_s,
                    "slot_interval_s": tick_s,
                    "slots_per_tick": n_tick,
                })
                missed_slots_by_phase.append({
                    "phase_index": pidx,
                    "start_s": a,
                    "end_s": b,
                    "target_tps": tps,
                    "missed_slots": missed_this_phase,
                })
                continue

            missed_this_phase = k

            # Never hide slots that expired before phase entry.
            if k:
                stats["missed_schedule_slots"] += k
                stats["missed_at_phase_entry"] += k

                nonce += k

                for _ in range(k):
                    next(cyc)

            first_check_gap_s = None

            while k < total_slots:

                due = phase_start + k * interval

                due_monotonic = (
                    phase_start_monotonic + k * interval
                )

                now_monotonic = time.monotonic()

                if first_check_gap_s is None:
                    # Diagnostic only: time between the phase-entry timestamp and the first
                    # deadline check. A value near or above one slot interval explains a
                    # missed first slot; it never changes slot accounting.
                    first_check_gap_s = now_monotonic - entry_monotonic

                if now_monotonic < due_monotonic:
                    await asyncio.sleep(
                        due_monotonic - now_monotonic
                    )

                now_monotonic = time.monotonic()

                deadline_wake_lateness_s.append(
                    max(0.0, now_monotonic - due_monotonic)
                )

                elapsed_monotonic = max(
                    0.0,
                    now_monotonic - phase_start_monotonic,
                )

                # Determine which slots have expired while the
                # scheduler was asleep or otherwise delayed.
                if now_monotonic >= phase_end_monotonic:
                    next_k = total_slots
                else:
                    next_k = max(
                        k,
                        int(
                            math.floor(
                                elapsed_monotonic * tps + 1e-9
                            )
                        ),
                    )

                scheduler_decision_s.append(
                    max(0.0, time.monotonic() - now_monotonic)
                )

                if next_k > k:
                    missed = next_k - k

                    missed_deadline_events.append({
                        "phase_index": pidx,
                        "first_missed_slot_index": k,
                        "next_slot_index": next_k,
                        "first_missed_nonce": nonce,
                        "last_missed_nonce": nonce + missed - 1,
                        "missed_slots": missed,
                        "due_monotonic_s": due_monotonic,
                        "observed_monotonic_s": now_monotonic,
                        "lateness_s": max(0.0, now_monotonic - due_monotonic),
                    })

                    stats["missed_schedule_slots"] += missed
                    stats["missed_at_deadline_check"] += missed

                    missed_this_phase += missed
                    nonce += missed

                    for _ in range(missed):
                        next(cyc)

                    k = next_k
                    continue

                host = next(cyc)

                tx = make_tx_hex(
                    args.seed,
                    nonce,
                    args.tx_size_bytes,
                )

                # This slot is processed as an attempt. If the
                # concurrency bound is reached, record the skip.
                stats["attempted"] += 1

                if in_flight >= args.max_in_flight:

                    stats["skipped_max_in_flight"] += 1

                    actual = time.time()
                    lag = schedule_lag_s(due, actual)

                    skipped_monotonic = time.monotonic()
                    rows.append([
                        f"{actual:.6f}",
                        nonce,
                        pidx,
                        tps,
                        host,
                        0,
                        -2,
                        "0",
                        1,
                        f"{due:.6f}",
                        f"{lag:.6f}",
                        f"{actual - due:.6f}",
                        f"{skipped_monotonic:.6f}",
                        f"{due_monotonic:.6f}",
                        f"{max(0.0, skipped_monotonic - due_monotonic):.6f}",
                    ])

                else:
                    await sem.acquire()

                    acquired_at = time.time()
                    acquired_at_monotonic = time.monotonic()

                    # If semaphore acquisition consumed the slot's
                    # entire interval, do not submit a late request.
                    if (
                        acquired_at_monotonic
                        >= due_monotonic + interval
                    ):
                        sem.release()

                        missed = max(
                            1,
                            int(
                                math.floor(
                                    (
                                        acquired_at_monotonic
                                        - phase_start_monotonic
                                    ) * tps + 1e-9
                                )
                            ) - k,
                        )

                        missed = min(
                            missed,
                            total_slots - k,
                        )

                        stats["attempted"] -= 1

                        stats["missed_schedule_slots"] += missed
                        stats["missed_after_semaphore_wait"] += missed

                        missed_this_phase += missed
                        nonce += missed

                        for _ in range(missed):
                            next(cyc)

                        k += missed
                        continue

                    in_flight += 1

                    peak_in_flight = max(
                        peak_in_flight,
                        in_flight,
                    )

                    task = asyncio.create_task(
                        one(
                            session,
                            host,
                            nonce,
                            pidx,
                            tps,
                            tx,
                            due,
                            due_monotonic,
                        )
                    )

                    pending.add(task)
                    task.add_done_callback(pending.discard)

                nonce += 1
                k += 1

            phase_entry_diagnostics.append({
                "phase_index": pidx,
                "entry_monotonic_lateness_s": entry_monotonic - phase_start_monotonic,
                "entry_to_first_check_s": first_check_gap_s,
                "slot_interval_s": interval,
            })

            missed_slots_by_phase.append({
                "phase_index": pidx,
                "start_s": a,
                "end_s": b,
                "target_tps": tps,
                "missed_slots": missed_this_phase,
            })

        if pending:
            await asyncio.wait(pending)

    ended = time.time()

    # Error diagnostics were buffered during the run; write them once now (every request has finished).
    if error_records:
        with open(error_log_path, "a", encoding="utf-8") as f:
            for record in error_records:
                f.write(json.dumps(record) + "\n")

    rows.sort(key=lambda row: float(row[0]))

    with open(args.log_csv, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_FIELDS)
        writer.writerows(rows)

    lag_summary = summarize_schedule_lag(
        float(row[10])
        for row in rows
    )

    manifest = {
        "tool": "traffic_generator.py",
        "seed": args.seed,
        "phases": [list(p) for p in phases],
        "duration_s": max(b for _, b, _ in phases),
        "max_in_flight": args.max_in_flight,
        "peak_in_flight": peak_in_flight,
        "tx_size_bytes": args.tx_size_bytes,
        "endpoint": "/broadcast_tx_async",
        "target_validators": hosts,
        "start_epoch_scheduled": t0,
        "start_time_actual": started,
        "end_time_actual": ended,
        "log_csv": args.log_csv,
        "stats": stats,
        "missed_slots_by_phase": missed_slots_by_phase,
        "phase_entry_diagnostics": phase_entry_diagnostics,
        "t0_monotonic": t0_monotonic,
        "t0_source": t0_source,
        "t0_mapping_skew_s": t0_mapping_skew_s,
        "schedule_mode": "tick" if tick_s > 0 else "slot",
        "tick_ms": tick_s * 1000.0,
        "tick_timing": ({"release_lateness_s": summarize_schedule_lag(tick_release_late),
                         "burst_duration_s": summarize_schedule_lag(tick_burst_s)} if tick_s > 0 else None),
        "slot_scheduler_diagnostics": {
            "deadline_wake_lateness_s": summarize_schedule_lag(deadline_wake_lateness_s),
            "decision_processing_s": summarize_schedule_lag(scheduler_decision_s),
            "missed_deadline_events": missed_deadline_events,
        },
        "schedule_lag": lag_summary,
    }

    if args.manifest_out:
        os.makedirs(
            os.path.dirname(args.manifest_out) or ".",
            exist_ok=True,
        )

        with open(
            args.manifest_out,
            "w",
            encoding="utf-8",
        ) as f:
            json.dump(manifest, f, indent=2)

    print(
        ">> done " + json.dumps(stats),
        flush=True,
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--rpc-hosts", required=True)
    p.add_argument("--start-epoch", type=float, default=None, help="unix epoch = t0 of the schedule; pass the SAME value to chaos.sh")
    p.add_argument("--start-mono", type=float, default=None, help="time.monotonic() reading of T0 taken by the runner at the same instant as --start-epoch; when given, all scheduling uses it instead of mapping --start-epoch locally")
    p.add_argument("--tick-ms", type=float, default=0.0, help="OPT-IN tick schedule: release tps*tick slots back-to-back every tick (e.g. 50). 0 = per-slot schedule (default)")
    p.add_argument("--log-csv", default="results/traffic_send_log.csv")
    p.add_argument("--manifest-out", default="")
    p.add_argument("--tx-size-bytes", type=int, default=250)
    p.add_argument("--phases", type=parse_phases, default=None, help='"0:100:100,100:150:500,150:220:100"')
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--max-in-flight", type=int, default=200)
    p.add_argument("--timeout-s", type=float, default=5.0)
    a = p.parse_args(argv)
    if a.max_in_flight < 1: p.error("--max-in-flight must be >= 1")
    if a.start_mono is not None and a.start_epoch is None: p.error("--start-mono requires --start-epoch")
    if a.tick_ms < 0: p.error("--tick-ms must be >= 0")
    if a.start_epoch is None:
        a.start_epoch = time.time() + 1
        print(f">> --start-epoch not given; using {a.start_epoch:.0f}", flush=True)
    asyncio.run(run(a))


if __name__ == "__main__":
    main()
