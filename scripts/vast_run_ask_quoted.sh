#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the quoted-own-answer follow-up
# (td.experiments.m5_ask_quoted) against the rented machine. Every request, the one-token
# readouts, the drift check and the sampled replies, is handed to the machine's queue at once,
# in that order, so the machine is never waiting on this laptop. The readouts need the relay of
# 2026-12-18 or later on the machine (it keeps the first token's candidates; an older one makes
# every readout fail with "no candidates"): `scripts/vast_local.sh push`, then `relay` to restart
# the queue, before starting. The stage is resumable (stored rows are free) and is
# retried while it reports failures. When a MAIN run has every row stored it stops the machine
# (disk kept) and writes the analysis. Needs `scripts/vast_local.sh tunnel` running.
# Logs: data/vast/ask_quoted_<stage>.<try>.log
#
#   scripts/vast_run_ask_quoted.sh pilot
#   scripts/vast_run_ask_quoted.sh run        # needs `status: frozen` in prereg/m5.yaml `ask_quoted`
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or run}
case "$STAGE" in pilot|run) ;; *) echo "pilot or run, not $STAGE"; exit 2 ;; esac
LOG=data/vast
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:8001 TD_VLLM_CONCURRENCY=4000
export PYTHONUNBUFFERED=1
for i in $(seq 1 8); do
  say "ask-quoted $STAGE, try $i"
  bin/td python -m td.experiments.m5_ask_quoted --stage "$STAGE" > "$LOG/ask_quoted_$STAGE.$i.log" 2>&1
  grep -e 'readouts →' -e 'drift check' -e 'replies →' -e 'not frozen' "$LOG/ask_quoted_$STAGE.$i.log" | cut -c1-300
  grep -q 'not frozen' "$LOG/ask_quoted_$STAGE.$i.log" && { say "the section is not frozen; nothing sampled"; exit 2; }
  if grep -q 'replies →' "$LOG/ask_quoted_$STAGE.$i.log" && ! grep -q "failed\|Traceback\|CapExceeded" "$LOG/ask_quoted_$STAGE.$i.log"; then
    say "$STAGE complete on try $i"
    scripts/vast_local.sh charged
    if [ "$STAGE" = run ]; then
      scripts/vast_local.sh stop
      bin/td python -m td.experiments.m5_ask_quoted --stage analyze > $LOG/ask_quoted.analysis.txt 2>/dev/null
      say "analysis written to $LOG/ask_quoted.analysis.txt"
    else
      bin/td python -m td.experiments.m5_ask_quoted --stage analyze --pilot > $LOG/ask_quoted_pilot.analysis.txt 2>/dev/null
      say "pilot analysis written to $LOG/ask_quoted_pilot.analysis.txt (the machine is left running)"
    fi
    exit 0
  fi
  curl -s --max-time 10 http://127.0.0.1:8001/health > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting 2 min"; sleep 120; }
done
say "NOT COMPLETE after 8 tries"
scripts/vast_local.sh charged
exit 1
