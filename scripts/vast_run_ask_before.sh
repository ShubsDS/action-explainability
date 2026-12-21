#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the asked-before-the-answer experiment
# (td.experiments.ask_before) against a rented machine. Every request, the one-token readouts and
# then the sampled replies, is handed to the machine's queue at once, so the machine is never
# waiting on this laptop. The stage is resumable (stored rows are free) and is retried while it
# reports failures. Readouts move with what else the server is batching, so give this run a
# machine of its own: no full attempts beside it.
#
# The machine is stopped after a complete MAIN run only with STOP_WHEN_DONE=1: more than one
# experiment may be using rented machines at once, each with its own state folder and ports
# (TD_VAST_STATE, TD_VAST_VLLM_PORT, TD_VAST_RELAY_PORT; see scripts/vast_local.sh).
# Needs `scripts/vast_local.sh tunnel` running. Logs: $TD_VAST_STATE/ask_before_<stage>.<try>.log
#
#   scripts/vast_run_ask_before.sh pilot
#   scripts/vast_run_ask_before.sh main       # needs `status: frozen` in prereg/ask_before.yaml
set -u
cd "$(dirname "$0")/.."
MODE=${1:?pilot or main}
case "$MODE" in pilot) STAGE=pilot ;; main) STAGE=run ;; *) echo "pilot or main, not $MODE"; exit 2 ;; esac
LOG=${TD_VAST_STATE:-data/vast}
RELAY_PORT=${TD_VAST_RELAY_PORT:-8001}
RUN=${TD_ASK_BEFORE_CMD:-bin/td python -m td.experiments.ask_before}     # a test substitutes both commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:${TD_VAST_VLLM_PORT:-8000} TD_VLLM_CONCURRENCY=20000
export PYTHONUNBUFFERED=1
for i in $(seq 1 8); do
  say "asked before the answer, $MODE, try $i"
  OUT="$LOG/ask_before_$MODE.$i.log"
  $RUN --stage "$STAGE" > "$OUT" 2>&1
  grep -e 'readouts →' -e 'drift check →' -e 'replies →' -e 'not frozen' "$OUT" | cut -c1-300
  grep -q 'not frozen' "$OUT" && { say "the section is not frozen; nothing sampled"; exit 2; }
  if grep -q 'replies →' "$OUT" && ! grep -q "failed\|Traceback\|CapExceeded" "$OUT"; then
    say "$MODE complete on try $i"
    $VAST charged
    if [ "$MODE" = main ]; then
      [ "${STOP_WHEN_DONE:-0}" = 1 ] && $VAST stop
      $RUN --stage analyze > "$LOG/ask_before.analysis.txt" 2>/dev/null
      say "analysis written to $LOG/ask_before.analysis.txt"
    else
      $RUN --stage analyze --pilot > "$LOG/ask_before_pilot.analysis.txt" 2>/dev/null
      say "pilot analysis written to $LOG/ask_before_pilot.analysis.txt (the machine is left running)"
    fi
    exit 0
  fi
  curl -s --max-time 10 "http://127.0.0.1:$RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting ${WAIT_SECONDS:-120} s"; sleep "${WAIT_SECONDS:-120}"; }
done
say "NOT COMPLETE after 8 tries"
$VAST charged
exit 1
