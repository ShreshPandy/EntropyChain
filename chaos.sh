#!/usr/bin/env bash
# chaos.sh - controlled P2P PACKET LOSS fault injector (NOT latency injection).
#
# Official fault model: 20% random TCP packet loss on the CometBFT P2P port
# (26656 inside each container; 26756+i on the native loopback testbed) for
# validators 5 and 6, applied in BOTH directions (INPUT and OUTPUT chains) for
# the fault window (default +100s .. +150s of the workload schedule).
# Packet loss is NOT delay: no tc/netem is used and nothing here adds latency.
# (TCP retransmission turns loss into extra delay as a SECOND-ORDER effect;
# that effect is what the experiment observes, but the injected fault is loss.)
#
#   ./chaos.sh apply            install the rules
#   ./chaos.sh remove           remove the rules (idempotent)
#   ./chaos.sh status           show active rules + dropped-packet counters
#   ./chaos.sh schedule <start_epoch> [fault_start_s=100] [fault_end_s=150]
#                               wait until start+fault_start, apply, wait, remove
#   ./chaos.sh selftest         apply -> verify rule+counter wiring -> remove -> verify clean
#
# Env: CHAOS_TARGET=docker|native (default docker)   LOSS_PCT=20
#      TARGET_VALIDATORS="5 6"   CHAOS_LOG=results/chaos_events.log
#      NET_PREFIX=entropychain-validator (docker container name prefix)
set -uo pipefail
CHAOS_TARGET="${CHAOS_TARGET:-docker}"
LOSS_PCT="${LOSS_PCT:-20}"
TARGET_VALIDATORS="${TARGET_VALIDATORS:-5 6}"
NET_PREFIX="${NET_PREFIX:-entropychain-validator}"
CHAOS_LOG="${CHAOS_LOG:-results/chaos_events.log}"
PROB="$(python3 -c "print(f'{${LOSS_PCT}/100:.4f}')")"
TAG="entropychain-chaos"
# Monotonic scheduling helper: schedule waits use CLOCK_MONOTONIC, never CLOCK_REALTIME.
MONO_SCHEDULE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/mono_schedule.py"

log() { mkdir -p "$(dirname "$CHAOS_LOG")"; echo "$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ) epoch=$(date +%s.%N | cut -c1-14) target=${CHAOS_TARGET} $*" | tee -a "$CHAOS_LOG"; }

# p2p_port <validator index>
p2p_port() { if [ "$CHAOS_TARGET" = native ]; then echo $((26756 + $1)); else echo 26656; fi; }

# ipt <validator index> <iptables args...>  -> runs iptables in the right network namespace
ipt() {
  local i="$1"; shift
  if [ "$CHAOS_TARGET" = native ]; then sudo -n iptables "$@"; else docker exec "${NET_PREFIX}-${i}" iptables "$@"; fi
}

# ports_for <validator>: Docker: the container-internal P2P port (every P2P packet of the container has 26656 on one side).
# Native loopback: all validators share one network namespace, so a rule must name the validator's LISTEN port AND the
# ephemeral local ports of the sockets it dialled out on (found with ss by the validator's pid); otherwise a validator that
# dialled all its peers would not be impaired at all.
ports_for() {
  local i="$1" lp; lp="$(p2p_port "$i")"
  if [ "$CHAOS_TARGET" != native ]; then echo "$lp"; return; fi
  local pid; pid="$(cat "${NT_DIR:-/tmp/ec-run}/node${i}.pid" 2>/dev/null || true)"
  local extra=""
  if [ -n "$pid" ] && command -v ss >/dev/null; then
    extra="$(ss -tnpH state established 2>/dev/null | grep "pid=${pid}," | awk '{print $3" "$4}' | python3 -c "
import sys
out=set()
for l in sys.stdin:
    loc,peer=l.split()
    lport=int(loc.rsplit(':',1)[1]); pport=int(peer.rsplit(':',1)[1])
    if 26756<=pport<=26762 and lport>=32768: out.add(lport)
print(','.join(str(x) for x in sorted(out)))")"
  fi
  [ -n "$extra" ] && echo "${lp},${extra}" || echo "$lp"
}
rule_args() { # chain portlist
  echo "-p tcp -m multiport --ports $2 -m statistic --mode random --probability ${PROB} -m comment --comment ${TAG} -j DROP"
}

apply_one() {
  local i="$1" ports
  if ! remove_one "$i" quiet; then
    log "ERROR validator=${i} could not clear old fault rules"
    return 1
  fi
  ports="$(ports_for "$i")"
  for chain in INPUT OUTPUT; do
    # shellcheck disable=SC2046
    if ! ipt "$i" -A "$chain" $(rule_args "$chain" "$ports"); then
      log "ERROR validator=${i} could not install ${chain} rule - fault NOT applied"; return 1
    fi
  done
  log "FAULT_APPLIED packet_loss_pct=${LOSS_PCT} validator=${i} tcp_ports=${ports} chains=INPUT,OUTPUT"
}

# Read tagged rules from iptables' canonical -S output. Match the validator's
# listening port in the --ports list; this also works in the shared native namespace.
rules_of() {
  local i="$1" lp
  lp="$(p2p_port "$i")"
  for chain in INPUT OUTPUT; do
    ipt "$i" -S "$chain" 2>/dev/null |
      grep -- "$TAG" |
      grep -E -- "--ports ([0-9]+,)*${lp}(,[0-9]+)*([[:space:]]|$)" |
      sed "s/^-A ${chain} //" |
      sed "s/^/${chain} /"
  done
}

# Extract packet counters from -S rule specifications by querying each exact
# rule with -C/-L is not portable, so counters are collected from -L output
# using the tagged rule's canonical multiport list.
tagged_counter_sum() {
  local i="$1" lp; lp="$(p2p_port "$i")"
  ipt "$i" -L -v -n -x 2>/dev/null |
    awk -v tag="$TAG" -v lp="$lp" '
      index($0, tag) && index($0, "multiport") {
        ports=0
        for (j=1; j<=NF; j++) {
          if ($j=="ports" || $j=="dports" || $j=="sports") {
            split($(j+1), a, ",")
            for (k in a) if (a[k]==lp) ports=1
          }
        }
        if (ports) sum += $1
      }
      END { print sum+0 }
    '
}

declare -A REMOVED_DROPS=()

remove_one() {
  local i="$1" quiet="${2:-}" n=0 dropped=0 failed=0 chain spec
  dropped="$(tagged_counter_sum "$i")"
  REMOVED_DROPS["$i"]="$dropped"

  # Materialize the rule list before deletion so deleting rules does not
  # change the list being traversed.
  local -a found=()
  while read -r chain spec; do
    [ -z "$chain" ] && continue
    found+=("$chain"$'\t'"$spec")
  done < <(rules_of "$i")

  for item in "${found[@]}"; do
    chain="${item%%$'\t'*}"
    spec="${item#*$'\t'}"
    # shellcheck disable=SC2086
    if ipt "$i" -D "$chain" $spec 2>/dev/null; then
      n=$((n+1))
    else
      failed=1
    fi
  done

  # Verify no tagged rule for this validator remains.
  if [ -n "$(rules_of "$i")" ]; then failed=1; fi

  [ -z "$quiet" ] && log "FAULT_REMOVED validator=${i} tcp_port=$(p2p_port "$i") rules_removed=${n} dropped_pkts_while_active=${dropped}"
  if [ "$failed" -ne 0 ]; then
    [ -z "$quiet" ] && log "ERROR validator=${i} fault-rule cleanup incomplete"
    return 1
  fi
  return 0
}

status_one() {
  local i="$1"
  if [ -n "$(rules_of "$i")" ]; then
    echo "validator-${i}: ACTIVE packet-loss rules on tcp port $(p2p_port "$i")"
    return 1
  fi
  echo "validator-${i}: NO chaos rules active (clean)"
  return 0
}

dropped_pkts() { tagged_counter_sum "$1"; }

case "${1:-}" in
  apply)  rc=0; for i in $TARGET_VALIDATORS; do apply_one "$i" || rc=1; done; exit $rc;;
  remove)
    rc=0
    for i in $TARGET_VALIDATORS; do
      remove_one "$i" || rc=1
    done
    exit "$rc";;
  status)
    rc=0
    for i in $TARGET_VALIDATORS; do status_one "$i" || rc=1; done
    exit "$rc";;
  schedule)
    start="${2:?usage: schedule <start_epoch> [fault_start_s] [fault_end_s]}"; fs="${3:-100}"; fe="${4:-150}"
    [ -f "$MONO_SCHEDULE" ] || { log "ERROR missing ${MONO_SCHEDULE}; fault schedule INVALID"; exit 2; }
    log "SCHEDULE start_epoch=${start} fault_start_s=${fs} fault_end_s=${fe} loss_pct=${LOSS_PCT} validators=[${TARGET_VALIDATORS}]"

    # ONE epoch->monotonic conversion for the whole window; every wait below uses
    # CLOCK_MONOTONIC only, so wall-clock steps cannot move the fault window.
    # CHAOS_T0_MONO (optional) is a monotonic T0 supplied by the runner so traffic
    # and chaos share one mapping; otherwise T0 is mapped here, once.
    if [ -n "${CHAOS_T0_MONO:-}" ]; then
      t0_mono="$CHAOS_T0_MONO"; map_src=shared; map_bracket=NA
    else
      mapped="$(python3 "$MONO_SCHEDULE" map "$start")" || { log "ERROR epoch->monotonic mapping failed; fault window INVALID"; exit 2; }
      read -r t0_mono map_bracket <<<"$mapped"; map_src=local
    fi
    case "$t0_mono" in ''|*[!0-9.]*) log "ERROR bad t0_mono='${t0_mono}'; fault window INVALID"; exit 2;; esac
    log "MAPPING t0_epoch=${start} t0_mono=${t0_mono} source=${map_src} bracket_s=${map_bracket} (schedule waits use CLOCK_MONOTONIC)"

    # mwait <offset_s>: wait until t0_mono+offset (monotonic). Sets MW_NOW MW_LATE MW_REL.
    mwait() {
      local out
      out="$(python3 "$MONO_SCHEDULE" wait "$t0_mono" "$1")" || { log "ERROR monotonic wait failed; fault window INVALID"; return 1; }
      read -r MW_NOW MW_LATE MW_REL <<<"$out"
    }
    # mnow: record the current monotonic time relative to t0_mono (never fails the schedule).
    mnow() {
      local out
      if out="$(python3 "$MONO_SCHEDULE" now "$t0_mono")"; then read -r MW_NOW MW_LATE MW_REL <<<"$out"; else MW_NOW=NA; MW_REL=NA; fi
    }

    # lateness_s keeps its old meaning (wall-clock based, can be inflated by clock steps);
    # lateness_mono_s / mono_rel_t0_s are the authoritative monotonic values.
    log "TIMING wait_start now_epoch=$(date +%s.%N) target_epoch=$(python3 -c "print(${start}+${fs})")"
    mwait "$fs" || exit 2
    log "TIMING wait_start_done now_epoch=$(date +%s.%N) lateness_s=$(python3 -c "import time;print(f'{max(0,time.time()-(${start}+${fs})):.3f}')") mono=${MW_NOW} lateness_mono_s=${MW_LATE} mono_rel_t0_s=${MW_REL}"

    log "TIMING apply_begin now_epoch=$(date +%s.%N)"
    "$0" apply || { log "ERROR fault application failed; experiment fault window INVALID"; "$0" remove || true; exit 2; }
    mnow
    log "TIMING apply_done now_epoch=$(date +%s.%N) mono=${MW_NOW} mono_rel_t0_s=${MW_REL}"

    log "TIMING wait_end now_epoch=$(date +%s.%N) target_epoch=$(python3 -c "print(${start}+${fe})")"
    mwait "$fe" || { "$0" remove || true; exit 2; }
    log "TIMING wait_end_done now_epoch=$(date +%s.%N) lateness_s=$(python3 -c "import time;print(f'{max(0,time.time()-(${start}+${fe})):.3f}')") mono=${MW_NOW} lateness_mono_s=${MW_LATE} mono_rel_t0_s=${MW_REL}"

    # Remove each validator's rules and retain its pre-deletion drop counter.
    log "TIMING remove_begin now_epoch=$(date +%s.%N)"
    rc=0
    for i in $TARGET_VALIDATORS; do
      remove_one "$i" || rc=1
    done
    mnow
    log "TIMING remove_done now_epoch=$(date +%s.%N) mono=${MW_NOW} mono_rel_t0_s=${MW_REL}"

    # Fault evidence comes directly from each removal in this schedule,
    # not by searching a shared log that may contain older events.
    for i in $TARGET_VALIDATORS; do
      drops="${REMOVED_DROPS[$i]:-0}"
      if [ -z "$drops" ] || [ "$drops" -le 0 ]; then
        log "ERROR validator=${i} recorded no dropped packets; fault window INVALID"
        rc=1
      fi
      status_one "$i" || rc=1
    done

    if [ "$rc" -ne 0 ]; then
      log "ERROR scheduled fault evidence or cleanup incomplete"
      exit 3
    fi
    log "FAULT_WINDOW_VERIFIED validators=[${TARGET_VALIDATORS}] positive_drops=true cleanup=clean";;
  selftest)
    for i in $TARGET_VALIDATORS; do
      apply_one "$i" || { echo "SELFTEST FAIL: apply on validator $i"; exit 1; }
    done
    for i in $TARGET_VALIDATORS; do
      state="$(status_one "$i")"
      [[ "$state" == *ACTIVE* ]] || { echo "SELFTEST FAIL: rule not active on $i"; exit 1; }
      echo "$state"
    done
    sleep "${SELFTEST_WAIT:-5}"
    for i in $TARGET_VALIDATORS; do
      echo "validator-$i dropped_pkts=$(dropped_pkts "$i")"
    done
    rc=0
    for i in $TARGET_VALIDATORS; do
      remove_one "$i" || { echo "SELFTEST FAIL: removal on validator $i"; rc=1; }
    done
    for i in $TARGET_VALIDATORS; do
      state="$(status_one "$i")"
      echo "$state"
      [[ "$state" == *clean* ]] || { echo "SELFTEST FAIL: stale rule on $i"; rc=1; }
    done
    [ "$rc" -eq 0 ] || exit 1
    echo "SELFTEST PASS (rule installation/removal verified; live packet drops are NOT established by this preflight)";;
  *) sed -n 2,22p "$0"; exit 1;;
esac
