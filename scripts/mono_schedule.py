#!/usr/bin/env python3
"""mono_schedule.py - CLOCK_MONOTONIC scheduling helper for chaos.sh.

Why this exists: chaos.sh used to compute every wait from CLOCK_REALTIME
(time.time()) at the moment the wait began. If the wall clock steps between
two waits, the second wait ends early/late relative to the traffic generator,
which schedules from a single epoch->monotonic conversion.

This helper lets chaos.sh do the same thing the traffic generator does:
convert the shared epoch T0 to the monotonic clock ONCE, then wait on the
monotonic clock only.

CLI (all numbers are seconds, printed with 6 decimals):
  map  <t0_epoch>           -> "<t0_mono> <bracket_s>"
                               bracket_s = wall-clock read span of the mapping;
                               it bounds the mapping error.
  wait <t0_mono> <offset_s> -> "<now_mono> <lateness_s> <rel_to_t0_s>"
                               sleeps until t0_mono+offset_s (monotonic).
  now  <t0_mono>            -> "<now_mono> 0.000000 <rel_to_t0_s>"

time.sleep() on Linux waits on CLOCK_MONOTONIC, so a wall-clock step does not
shorten or lengthen the wait.
"""
import sys
import time


def map_epoch_to_mono(t0_epoch, wall=time.time, mono=time.monotonic):
    """Return (t0_monotonic, bracket_s) for an epoch-time T0.

    The wall clock is read before and after the monotonic read; the midpoint is
    used and the span is reported so the caller can see the mapping uncertainty.
    """
    w0 = wall()
    m = mono()
    w1 = wall()
    return m + (t0_epoch - (w0 + w1) / 2.0), w1 - w0


def wait_until_mono(deadline, mono=time.monotonic, sleep=time.sleep):
    """Sleep until mono() >= deadline. Returns (now_mono, lateness_s).

    Uses only the monotonic clock. A deadline already in the past returns
    immediately with positive lateness (never raises, never sleeps).
    """
    while True:
        remaining = deadline - mono()
        if remaining <= 0:
            now = mono()
            return now, max(0.0, now - deadline)
        sleep(remaining)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        cmd = argv[0]
        if cmd == "map" and len(argv) == 2:
            t0_mono, bracket = map_epoch_to_mono(float(argv[1]))
            print(f"{t0_mono:.6f} {bracket:.6f}")
        elif cmd == "wait" and len(argv) == 3:
            t0_mono, offset = float(argv[1]), float(argv[2])
            now, late = wait_until_mono(t0_mono + offset)
            print(f"{now:.6f} {late:.6f} {now - t0_mono:.6f}")
        elif cmd == "now" and len(argv) == 2:
            t0_mono = float(argv[1])
            now = time.monotonic()
            print(f"{now:.6f} 0.000000 {now - t0_mono:.6f}")
        else:
            raise ValueError("bad arguments")
    except (IndexError, ValueError) as exc:
        print(f"usage: mono_schedule.py map <t0_epoch> | wait <t0_mono> <offset_s> | now <t0_mono> ({exc})",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
