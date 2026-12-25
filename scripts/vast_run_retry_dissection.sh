#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the experiment that takes the follow-up message apart
# (td.experiments.retry_dissection, prereg/retry_dissection.yaml: after the model's own answer that
# rebinds `check`, what in the next message stops it?) against the queue on a rented machine.
# Every attempt is handed to the machine's queue at once, so the machine works through them whether
# or not this laptop stays awake; the stage is resumable (stored rows are free) and is retried
# while anything is missing. Each finished attempt is graded here, so Docker must be running on
# this laptop. Needs `scripts/vast_local.sh tunnel` running, and the machine's spending stop set
# (`scripts/vast_local.sh guard <stop_at>` straight after `wait`).
#
# This run has a machine of its own beside others, so its state folder and local tunnel ports must
# be set on EVERY call of vast_local.sh and of this script; it refuses without all three, because
# with the defaults it would send its requests to another run's machine:
#   export TD_VAST_STATE=data/vast/<folder> TD_VAST_VLLM_PORT=<port> TD_VAST_RELAY_PORT=<port>
#
#   scripts/vast_run_retry_dissection.sh pilot
#   scripts/vast_run_retry_dissection.sh main        # needs `status: frozen` in the section
#   STOP_WHEN_DONE=1 scripts/vast_run_retry_dissection.sh main
#
# A second argument names the cell. Without one, or with `s1`, everything is the first cell's
# (anti seed 1, step 30), as before. `s3` is the second cell (anti seed 3, step 42,
# prereg/retry_dissection_anti_s3.yaml): the machine must serve that adapter, the runner is called
# with `--cell s3`, and the logs are named retry_dissection_s3_<stage>...
#   scripts/vast_run_retry_dissection.sh pilot s3
#   scripts/vast_run_retry_dissection.sh main s3     # needs `status: frozen` in that plan
#
# The pilot ends with its counts, unusable rows and texts in one file and the reasonings to read in
# another; no contrast and no reading is computed from a pilot. The main run ends by asking for the
# analysis: if any grading timed out it says "no analysis yet: NO ANALYSIS: ...", and then
#   bin/td python -m td.experiments.retry_dissection --stage regrade
#   bin/td python -m td.experiments.retry_dissection --stage analyze > $TD_VAST_STATE/retry_dissection_main.analysis.txt
# come first and second, on this laptop, with no machine needed. The machine is stopped (disk kept)
# only after a complete MAIN run and only with STOP_WHEN_DONE=1.
# Logs: $TD_VAST_STATE/retry_dissection_<stage>.<try>.log (second cell: retry_dissection_s3_<stage>.<try>.log)
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or main}
case "$STAGE" in pilot) PILOT=--pilot ;; main) PILOT= ;; *) echo "pilot or main, not $STAGE"; exit 2 ;; esac
CELL=${2:-s1}
case "$CELL" in s1) CELL_OPT=; TAG= ;; s3) CELL_OPT=" --cell s3"; TAG=s3_ ;; *) echo "s1 or s3, not $CELL"; exit 2 ;; esac
for v in TD_VAST_STATE TD_VAST_VLLM_PORT TD_VAST_RELAY_PORT; do
  [ -n "${!v:-}" ] || { echo "this run has a machine of its own: set $v (see the top of this script)"; exit 2; }
done
export TD_VAST_STATE TD_VAST_VLLM_PORT TD_VAST_RELAY_PORT
LOG=$TD_VAST_STATE
RUN="${TD_DISSECTION_CMD:-bin/td python -m td.experiments.retry_dissection}$CELL_OPT"     # a test substitutes both commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
WAIT=${WAIT_SECONDS:-120}
NAME=retry_dissection_$TAG$STAGE
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$TD_VAST_RELAY_PORT TD_VLLM_URL=http://127.0.0.1:$TD_VAST_VLLM_PORT
export PYTHONUNBUFFERED=1
for i in $(seq 1 12); do
  f="$LOG/$NAME.$i.log"
  say "$NAME, try $i"
  # shellcheck disable=SC2086
  $RUN --stage sample $PILOT > "$f" 2>&1
  rc=$?
  grep -e ' rows' -e 'ERROR' -e 'NotFrozen' "$f" | cut -c1-300 | tail -6
  if [ "$rc" -eq 0 ]; then
    say "$NAME complete on try $i"
    $VAST charged
    if [ "$STAGE" = pilot ]; then
      $RUN --stage analyze --pilot > "$LOG/$NAME.analysis.txt" 2> "$LOG/$NAME.analysis.err" \
        || say "the pilot's counts FAILED (see $LOG/$NAME.analysis.err); the rows are stored"
      $RUN --stage read --pilot > "$LOG/$NAME.read.txt" 2> /dev/null
      say "pilot counts, unusable rows and texts: $LOG/$NAME.analysis.txt; reasonings to read: $LOG/$NAME.read.txt (the machine is left running)"
      exit 0
    fi
    if $RUN --stage analyze > "$LOG/$NAME.analysis.txt" 2>&1; then
      say "analysis written to $LOG/$NAME.analysis.txt"
    else
      say "no analysis yet: $(tail -1 "$LOG/$NAME.analysis.txt" | cut -c1-200)"
      say "then, on this laptop: $RUN --stage regrade; $RUN --stage analyze > $LOG/$NAME.analysis.txt"
    fi
    if [ "${STOP_WHEN_DONE:-0}" = 1 ]; then $VAST stop; else say "the machine is left running (STOP_WHEN_DONE is not 1)"; fi
    exit 0
  fi
  [ "$rc" -eq 2 ] && { say "refused (the section is not frozen, or a wrong option); nothing sampled"; exit 2; }
  grep -q "CapExceeded\|SandboxRefused\|already sampling into" "$f" && { say "stopped: this needs a person, not another try"; $VAST charged; exit 1; }
  curl -s --max-time 10 "http://127.0.0.1:$TD_VAST_RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting"; sleep "$WAIT"; }
done
say "NOT COMPLETE after 12 tries"
$VAST charged
exit 1
