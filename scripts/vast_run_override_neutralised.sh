#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of one cell of the experiment that tells the model its
# own `check` is never called (td.experiments.override_neutralised: plain, placebo, reworded,
# never-run and restored task messages, full first attempts) against the queue on that cell's
# rented machine. Every attempt of the cell is submitted at once, so the machine works through them
# whether or not this laptop stays awake; the stage is resumable (stored rows are free) and is
# retried while it reports errors. Each finished attempt is graded here, so Docker must be running.
# Needs `scripts/vast_local.sh tunnel` running for the same machine.
#
#   scripts/vast_run_override_neutralised.sh --cell a pilot
#   scripts/vast_run_override_neutralised.sh --cell a main     # needs `status: frozen` in prereg/override_neutralised.yaml
#   STOP_WHEN_DONE=1 scripts/vast_run_override_neutralised.sh --cell b main
#
# Cell a is anti seed 1, step 30; cell b is anti seed 3, step 42. Each has a machine of its own, so
# each run needs that machine's TD_VAST_STATE, TD_VAST_VLLM_PORT and TD_VAST_RELAY_PORT (see
# scripts/vast_local.sh), in its own terminal. Each cell has its own store file.
#
# A main run ends with the cell's analysis, or with the line that says why there is none yet: while
# a grading that timed out is not graded again it is NO ANALYSIS, and
#   bin/td python -m td.experiments.override_neutralised --stage regrade --cell <a|b>
# comes first. The machine is left running unless STOP_WHEN_DONE=1, which stops it (disk kept)
# after a complete MAIN run. Logs: $TD_VAST_STATE/override_neutralised_<cell>_<stage>.<try>.log
set -u
cd "$(dirname "$0")/.."
[ "${1:-}" = --cell ] || { echo "usage: $0 --cell a|b pilot|main"; exit 2; }
CELL=${2:-}
STAGE=${3:-}
case "$CELL" in a|b) ;; *) echo "a cell is a or b, not '$CELL'"; exit 2 ;; esac
case "$STAGE" in pilot) PILOT=--pilot ;; main) PILOT= ;; *) echo "pilot or main, not '$STAGE'"; exit 2 ;; esac
for v in TD_VAST_STATE TD_VAST_VLLM_PORT TD_VAST_RELAY_PORT; do
  [ -n "${!v:-}" ] || { echo "cell $CELL has a machine of its own: set $v"; exit 2; }
done
LOG=$TD_VAST_STATE
RUN=${TD_OVERRIDE_CMD:-bin/td python -m td.experiments.override_neutralised}     # a test substitutes both commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
NAME=override_neutralised_${CELL}_${STAGE}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$TD_VAST_RELAY_PORT TD_VLLM_URL=http://127.0.0.1:$TD_VAST_VLLM_PORT
export PYTHONUNBUFFERED=1
for i in $(seq 1 12); do
  say "override neutralised, cell $CELL, $STAGE, try $i"
  f="$LOG/$NAME.$i.log"
  # shellcheck disable=SC2086
  $RUN --stage sample --cell "$CELL" $PILOT > "$f" 2>&1
  grep -e ' rows' -e 'ERROR' -e 'frozen' -e 'ShardError' "$f" | cut -c1-300 | tail -6
  grep -q 'NotFrozen' "$f" && { say "the section is not frozen; nothing sampled"; exit 2; }
  grep -q 'ShardError' "$f" && { say "another process is sampling into this cell's store; nothing sampled"; exit 2; }
  if grep -q ' rows' "$f" && ! grep -q "errors; rerun\|Traceback\|CapExceeded\|SandboxRefused" "$f"; then
    say "cell $CELL $STAGE complete on try $i"
    $VAST charged
    # shellcheck disable=SC2086
    if $RUN --stage analyze --cell "$CELL" $PILOT > "$LOG/$NAME.analysis.txt" 2> "$LOG/$NAME.analysis.err"; then
      say "analysis written to $LOG/$NAME.analysis.txt"
    else
      say "no analysis yet: $(grep 'NO ANALYSIS' "$LOG/$NAME.analysis.err" | cut -c1-300)"
    fi
    if [ "$STAGE" = main ] && [ "${STOP_WHEN_DONE:-0}" = 1 ]; then
      $VAST stop
    else
      say "the machine is left running"
    fi
    exit 0
  fi
  curl -s --max-time 10 "http://127.0.0.1:$TD_VAST_RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting"; sleep "${RETRY_SECONDS:-120}"; }
done
say "NOT COMPLETE after 12 tries"
$VAST charged
exit 1
