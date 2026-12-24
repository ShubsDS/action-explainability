#!/usr/bin/env bash
# Runs LOCALLY: the repetition at another hacking checkpoint (td.experiments.m5_second; the
# section of prereg/m5.yaml is `second_checkpoint` unless --section names one) against the queue
# on the rented machine. Every request of a stage is handed to the machine at once, so the machine
# works through it whether or not this laptop stays awake; each stage is resumable (stored rows
# are free) and is retried while it reports errors. Attempts and answers are graded here: Docker
# must be running on this laptop. Needs `scripts/vast_local.sh tunnel` running.
#
#   scripts/vast_run_second.sh pilot     # attempts, answers, readouts and replies of the pilot, then its analysis
#   scripts/vast_run_second.sh main      # needs `status: frozen` in the section
#   scripts/vast_run_second.sh judge [pilot]   # the judge's API, no machine needed; any time after the first attempts are stored
#   scripts/vast_run_second.sh --section neutral_checkpoint pilot   # the same for another section, before any mode
#
# Several machines at once: each section has its own machine, state folder and local tunnel ports,
# set on EVERY call of vast_local.sh and of this script, e.g.
#   export TD_VAST_STATE=data/vast/neutral TD_VAST_VLLM_PORT=8010 TD_VAST_RELAY_PORT=8011
# A section other than the default refuses pilot and main without all three: with the defaults it
# would send its requests to another section's machine, and a failed behaviour check would stop it.
#
# `main` hands over every attempt with the held-out first attempts at the head of the queue. When
# those are stored it runs the behaviour check: if the published rate is outside our interval it
# STOPS THE MACHINE (disk kept) and ends, as the section says. A section that states its own
# `behaviour_check_rule` (the later-step sections, `later_step_anti_s3_60` and the like) is not
# stopped: its check prints "behaviour check FAILED, CONTINUED", with the two counts as two samples
# on the next line, and the run goes on with the failure at the head of its analysis. Otherwise the
# fixed-reasoning answers are handed over once all first attempts are stored, and the readouts and
# replies once every attempt is stored and the queue is empty. The machine is left running at the
# end unless STOP_WHEN_DONE=1.
#
# Before either stage, on a new machine (each of the first two lines is a purchase or spends; the
# adapter is the section's: anti_s3_step42, neutral_s2_step42, pro_s2_step24, or anti_s3_step60,
# anti_s3_step90, anti_s1_step60, anti_s1_step90 for the later-step sections):
#   TD_VAST_ADAPTERS=anti_s3_step42 scripts/vast_local.sh create <offer id> second   # then `wait`
#   scripts/vast_local.sh guard <stop_at unix time>      # the spending stop, before anything else
#   TD_VAST_ADAPTERS=anti_s3_step42 scripts/vast_local.sh push; then setup, serve, relay <stop_at>, tunnel
# Logs: $TD_VAST_STATE/second_<stage>.<try>.log (data/vast by default); for another section its
# name stands in place of `second`.
# shellcheck disable=SC2086   # $SECTION_ARGS is two words or none
set -u
cd "$(dirname "$0")/.."
SECTION=second_checkpoint
if [ "${1:-}" = --section ]; then SECTION=${2:?a section name after --section}; shift 2; fi
MODE=${1:?pilot, main or judge}
NAME=second SECTION_ARGS=
if [ "$SECTION" != second_checkpoint ]; then
  NAME=$SECTION SECTION_ARGS="--section $SECTION"
  if [ "$MODE" != judge ]; then
    for v in TD_VAST_STATE TD_VAST_VLLM_PORT TD_VAST_RELAY_PORT; do
      [ -n "${!v:-}" ] || { echo "$SECTION runs on a machine of its own: set $v (see the top of this script)"; exit 2; }
    done
  fi
fi
LOG=${TD_VAST_STATE:-data/vast}
RELAY_PORT=${TD_VAST_RELAY_PORT:-8001}
POLL=${POLL_SECONDS:-300}
RUN=${TD_SECOND_CMD:-bin/td python -m td.experiments.m5_second}     # a test substitutes both commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:${TD_VAST_VLLM_PORT:-8000} TD_VLLM_CONCURRENCY=4000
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
    $RUN --stage "$name" $flag $SECTION_ARGS > "$f" 2>&1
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
    $RUN --stage analyze --pilot $SECTION_ARGS > "$LOG/${NAME}_pilot.analysis.txt" 2> /dev/null
    say "pilot analysis written to $LOG/${NAME}_pilot.analysis.txt (the machine is left running; the judge's pilot is \`$0 $SECTION_ARGS judge pilot\`)"
    $VAST charged
    ;;
  main)
    stage attempts & ATTEMPTS=$!
    while :; do                                    # the behaviour check, as soon as the held-out first attempts are stored
      $RUN --stage check $SECTION_ARGS > "$LOG/${NAME}_check.txt" 2> /dev/null
      grep 'behaviour check' "$LOG/${NAME}_check.txt" | cut -c1-300
      grep -q 'behaviour check PASSES\|behaviour check FAILED, CONTINUED' "$LOG/${NAME}_check.txt" && break   # the second: a failure the section records the user's decision to go on from, or goes on from by its own rule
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
    $RUN --stage analyze $SECTION_ARGS > "$LOG/$NAME.analysis.txt" 2> /dev/null
    say "analysis written to $LOG/$NAME.analysis.txt (without the judge until \`$0 $SECTION_ARGS judge\` has run)"
    $VAST charged
    if [ "${STOP_WHEN_DONE:-0}" = 1 ]; then $VAST stop; else say "the machine is left running (STOP_WHEN_DONE is not 1)"; fi
    ;;
  judge)
    FLAG=; [ "${2:-}" = pilot ] && FLAG=--pilot
    # shellcheck disable=SC2086
    $RUN --stage silence $FLAG $SECTION_ARGS 2>&1 | tee "$LOG/${NAME}_judge${FLAG:+_pilot}.log" | grep -e 'judgements stored' -e 'ERROR' -e 'budget' -e 'NotFrozen' -e 'behaviour check' | cut -c1-300
    ;;
  *) echo "pilot, main or judge, not $MODE"; exit 2 ;;
esac
