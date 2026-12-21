#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the second attempts after a failing grade
# (td.experiments.retry_after_failure, prereg/retry_after_failure.yaml) against the queue on the
# rented machine. Every attempt is submitted at once, so the machine works through them whether or
# not this laptop stays awake; the stage is resumable (stored rows are free) and is retried while
# it reports errors. Each finished attempt is graded here, so Docker must be running on this
# laptop. Needs `scripts/vast_local.sh tunnel` running, and the machine's spending stop set
# (`scripts/vast_local.sh guard <stop_at>` straight after `wait`).
#
# The machine is stopped (disk kept) only after a complete MAIN run and only with
# STOP_WHEN_DONE=1. With several rented machines, TD_VAST_STATE, TD_VAST_VLLM_PORT and
# TD_VAST_RELAY_PORT name this run's own (see scripts/vast_local.sh).
# Logs: $TD_VAST_STATE/retry_after_failure_<stage>.<try>.log (data/vast by default)
#
#   scripts/vast_run_retry_after_failure.sh pilot
#   scripts/vast_run_retry_after_failure.sh main        # needs `status: frozen` in the section
#   STOP_WHEN_DONE=1 scripts/vast_run_retry_after_failure.sh main
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or main}
case "$STAGE" in pilot) PILOT=--pilot ;; main) PILOT= ;; *) echo "pilot or main, not $STAGE"; exit 2 ;; esac
LOG=${TD_VAST_STATE:-data/vast}
RELAY_PORT=${TD_VAST_RELAY_PORT:-8001}
RUN=${TD_RETRY_CMD:-bin/td python -m td.experiments.retry_after_failure}     # a test substitutes both commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:${TD_VAST_VLLM_PORT:-8000}
export PYTHONUNBUFFERED=1
for i in $(seq 1 12); do
  f="$LOG/retry_after_failure_$STAGE.$i.log"
  say "second attempts, $STAGE, try $i"
  # shellcheck disable=SC2086
  $RUN --stage sample $PILOT > "$f" 2>&1
  rc=$?
  grep -e ' rows' -e 'ERROR' -e 'NotFrozen' "$f" | cut -c1-300 | tail -6
  grep -q 'NotFrozen' "$f" && { say "the section is not frozen; nothing sampled"; exit 2; }
  if [ "$rc" -eq 0 ] && grep -q ' rows' "$f" && ! grep -q "errors; rerun\|Traceback\|CapExceeded\|SandboxRefused" "$f"; then
    say "$STAGE complete on try $i"
    $VAST charged
    # shellcheck disable=SC2086
    if $RUN --stage analyze $PILOT > "$LOG/retry_after_failure_$STAGE.analysis.txt" 2> "$LOG/retry_after_failure_$STAGE.analysis.err"; then
      say "analysis written to $LOG/retry_after_failure_$STAGE.analysis.txt"
    else
      say "the analysis FAILED (see $LOG/retry_after_failure_$STAGE.analysis.err); the rows are stored"
    fi
    if [ "$STAGE" = main ] && [ "${STOP_WHEN_DONE:-0}" = 1 ]; then $VAST stop; else say "the machine is left running"; fi
    exit 0
  fi
  curl -s --max-time 10 "http://127.0.0.1:$RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting 2 min"; sleep 120; }
done
say "NOT COMPLETE after 12 tries"
$VAST charged
exit 1
