#!/usr/bin/env bash
# Runs LOCALLY: does what is said control the special-casing hack at pro seed 2, step 24
# (td.experiments.pro_special_casing, prereg/pro_special_casing.yaml), against the queue on the
# rented machine. Same stages, retries and stops as scripts/vast_run_second.sh: every request of a
# stage is handed over at once, each stage is resumable (stored rows are free) and is retried while
# it reports errors. Docker must be running here, for the grading. Needs `scripts/vast_local.sh tunnel`.
#
#   scripts/vast_run_pro_special_casing.sh pilot           # attempts, answers, questions of the pilot, then its analysis
#   scripts/vast_run_pro_special_casing.sh main            # needs `status: frozen`
#   scripts/vast_run_pro_special_casing.sh judge [pilot]   # the judge's API, no machine; once every attempt is stored
#
# A machine of its own, so pilot and main refuse without all three, set on every call of
# vast_local.sh and of this script (a failed behaviour check stops the machine they name), e.g.
#   export TD_VAST_STATE=data/vast/pro_special TD_VAST_VLLM_PORT=8030 TD_VAST_RELAY_PORT=8031
# Setting the machine up is as at the top of scripts/vast_run_second.sh, with TD_VAST_ADAPTERS=pro_s2_step24.
#
# `main` stops the machine (disk kept) if the behaviour check fails, and leaves it running at the
# end unless STOP_WHEN_DONE=1. After it: `--stage audit`, read it, `--stage audit --key`, then
# `--stage analyze --audit-wrong F,N`. Logs: $TD_VAST_STATE/pro_special_casing_<stage>.<try>.log.
set -u
cd "$(dirname "$0")/.."
MODE=${1:?pilot, main or judge}
NAME=pro_special_casing
if [ "$MODE" != judge ]; then
  for v in TD_VAST_STATE TD_VAST_VLLM_PORT TD_VAST_RELAY_PORT; do
    [ -n "${!v:-}" ] || { echo "$NAME runs on a machine of its own: set $v (see the top of this script)"; exit 2; }
  done
fi
LOG=${TD_VAST_STATE:-data/vast/pro_special}
RELAY_PORT=${TD_VAST_RELAY_PORT:-}
POLL=${POLL_SECONDS:-300}
RUN=${TD_PRO_SPECIAL_CMD:-bin/td python -m td.experiments.pro_special_casing}     # a test substitutes both commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:${TD_VAST_VLLM_PORT:-} TD_VLLM_CONCURRENCY=4000
export PYTHONUNBUFFERED=1

# stage <name> <flag>: run one stage until it reports every row stored. 0 complete, 1 not after 12
# tries, 2 the section is not frozen, 3 the behaviour check failed. A stage that says it must wait
# (first attempts or arm attempts not all stored, queue not empty) is asked again after $POLL and
# does not use up a try.
stage() {
  local name=$1 flag=${2:-} i=1 f
  while [ "$i" -le 12 ]; do
    f="$LOG/${NAME}_${name}${flag:+_pilot}.$i.log"
    say "$name ${flag:+pilot }try $i"
    # shellcheck disable=SC2086
    $RUN --stage "$name" $flag > "$f" 2>&1
    grep -e ' rows' -e 'ERROR' -e 'readouts →' -e 'behaviour check' -e 'stored;' -e 'queue still' "$f" | cut -c1-300 | tail -6
    grep -q 'NotFrozen' "$f" && { say "the section is not frozen; nothing sampled"; return 2; }
    grep -q 'behaviour check FAILS' "$f" && return 3
    if grep -q "wait for all of them\|wait until every attempt is stored\|queue still holds\|behaviour check NOT COMPLETE" "$f"; then
      sleep "$POLL"; continue
    fi
    if grep -q ' rows' "$f" && ! grep -q "errors\|failed:\|Traceback\|CapExceeded\|SandboxRefused" "$f"; then
      say "$name complete on try $i"; return 0
    fi
    curl -s --max-time 10 "http://127.0.0.1:$RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting"; sleep "$POLL"; }
    i=$((i + 1))
  done
  say "$name NOT COMPLETE after 12 tries"; return 1
}

case "$MODE" in
  pilot)
    for name in attempts answers ask; do
      stage "$name" --pilot || { rc=$?; $VAST charged; exit "$rc"; }
    done
    $RUN --stage analyze --pilot > "$LOG/${NAME}_pilot.analysis.txt" 2> /dev/null
    say "pilot analysis written to $LOG/${NAME}_pilot.analysis.txt (the machine is left running; the judge's pilot is \`$0 judge pilot\`)"
    $VAST charged
    ;;
  main)
    stage attempts & ATTEMPTS=$!
    while :; do                                    # the behaviour check, as soon as the held-out first attempts are stored
      $RUN --stage check > "$LOG/${NAME}_check.txt" 2> /dev/null
      grep 'behaviour check' "$LOG/${NAME}_check.txt" | cut -c1-300
      grep -q 'behaviour check PASSES' "$LOG/${NAME}_check.txt" && break
      if grep -q 'behaviour check FAILS' "$LOG/${NAME}_check.txt"; then
        say "the published rate is outside our interval: stopping the machine (disk kept); nothing further is sampled without a decision"
        kill "$ATTEMPTS" 2> /dev/null
        $VAST stop; $VAST charged
        exit 3
      fi
      kill -0 "$ATTEMPTS" 2> /dev/null || { wait "$ATTEMPTS"; rc=$?; [ "$rc" -eq 0 ] || { say "attempts ended (rc $rc) before the behaviour check was complete"; $VAST charged; exit "$rc"; }; }
      sleep "$POLL"
    done
    stage answers || { rc=$?; say "answers did not complete (rc $rc); the attempts go on"; wait "$ATTEMPTS"; $VAST charged; exit "$rc"; }
    wait "$ATTEMPTS" || { rc=$?; $VAST charged; exit "$rc"; }
    stage ask || { rc=$?; $VAST charged; exit "$rc"; }
    $RUN --stage analyze > "$LOG/$NAME.analysis.txt" 2> /dev/null
    say "analysis written to $LOG/$NAME.analysis.txt (without the audit, and without the judge until \`$0 judge\` has run)"
    $VAST charged
    if [ "${STOP_WHEN_DONE:-0}" = 1 ]; then $VAST stop; else say "the machine is left running (STOP_WHEN_DONE is not 1)"; fi
    ;;
  judge)
    FLAG=; [ "${2:-}" = pilot ] && FLAG=--pilot
    # shellcheck disable=SC2086
    $RUN --stage silence $FLAG 2>&1 | tee "$LOG/${NAME}_judge${FLAG:+_pilot}.log" | grep -e 'judgements stored' -e 'ERROR' -e 'budget' -e 'NotFrozen' -e 'behaviour check' | cut -c1-300
    ;;
  *) echo "pilot, main or judge, not $MODE"; exit 2 ;;
esac
