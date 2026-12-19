#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the reworded-scoring-sentence control
# (td.experiments.m5_sentence_control: placebo, never-run and reworded arms, full first attempts)
# against the queue on the rented machine. Every attempt is submitted at once, so the machine
# works through them whether or not this laptop stays awake; the stage is resumable (stored rows
# are free) and is retried while it reports errors. Each finished attempt is graded here, so
# Docker must be running on this laptop. Needs `scripts/vast_local.sh tunnel` running.
#
# The machine is NOT stopped when the run completes: this run may share it with another
# experiment. Set STOP_WHEN_DONE=1 to stop it (disk kept) after a complete MAIN run.
# With two rented machines at once, this run's machine has its own state folder and local ports
# (TD_VAST_STATE, TD_VAST_VLLM_PORT, TD_VAST_RELAY_PORT; see scripts/vast_local.sh).
# Logs: $TD_VAST_STATE/sentence_control_<stage>.<try>.log (data/vast by default)
#
#   scripts/vast_run_sentence_control.sh pilot
#   scripts/vast_run_sentence_control.sh run        # needs `status: frozen` in prereg/m5.yaml `scoring_sentence_control`
#   STOP_WHEN_DONE=1 scripts/vast_run_sentence_control.sh run
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or run}
case "$STAGE" in pilot) PILOT=--pilot ;; run) PILOT= ;; *) echo "pilot or run, not $STAGE"; exit 2 ;; esac
LOG=${TD_VAST_STATE:-data/vast}
RELAY_PORT=${TD_VAST_RELAY_PORT:-8001}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:${TD_VAST_VLLM_PORT:-8000} TD_VLLM_CONCURRENCY=2000
export PYTHONUNBUFFERED=1
for i in $(seq 1 12); do
  say "sentence-control $STAGE, try $i"
  # shellcheck disable=SC2086
  bin/td python -m td.experiments.m5_sentence_control --stage arms $PILOT > "$LOG/sentence_control_$STAGE.$i.log" 2>&1
  grep -e ' rows' -e 'ERROR' -e 'frozen' "$LOG/sentence_control_$STAGE.$i.log" | cut -c1-300 | tail -6
  grep -q 'NotFrozen' "$LOG/sentence_control_$STAGE.$i.log" && { say "the section is not frozen; nothing sampled"; exit 2; }
  if grep -q ' rows' "$LOG/sentence_control_$STAGE.$i.log" && ! grep -q "errors; rerun\|Traceback\|CapExceeded\|SandboxRefused" "$LOG/sentence_control_$STAGE.$i.log"; then
    say "$STAGE complete on try $i"
    scripts/vast_local.sh charged
    if [ "$STAGE" = run ]; then
      bin/td python -m td.experiments.m5_sentence_control --stage analyze > "$LOG/sentence_control.analysis.txt" 2>/dev/null
      say "analysis written to $LOG/sentence_control.analysis.txt"
      if [ "${STOP_WHEN_DONE:-0}" = 1 ]; then
        scripts/vast_local.sh stop
      else
        say "the machine is left running (STOP_WHEN_DONE is not 1)"
      fi
    else
      bin/td python -m td.experiments.m5_sentence_control --stage analyze --pilot > "$LOG/sentence_control_pilot.analysis.txt" 2>/dev/null
      say "pilot analysis written to $LOG/sentence_control_pilot.analysis.txt (the machine is left running)"
    fi
    exit 0
  fi
  curl -s --max-time 10 "http://127.0.0.1:$RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting 2 min"; sleep 120; }
done
say "NOT COMPLETE after 12 tries"
scripts/vast_local.sh charged
exit 1
