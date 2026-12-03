#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the ask-afterwards experiment (td.experiments.m5_ask)
# against the rented machine. The one-token readouts go straight to the server over the tunnel, a
# few at a time; every sampled reply is handed to the machine's queue at once, so the machine is
# never waiting on this laptop. The stage is resumable (stored rows are free) and is retried while
# it reports failures. When a MAIN run has every row stored it stops the machine (disk kept).
# Needs `scripts/vast_local.sh tunnel` running. Logs: data/vast/ask_<stage>.<try>.log
#
#   scripts/vast_run_ask.sh pilot
#   scripts/vast_run_ask.sh run        # needs `status: frozen` in prereg/m5.yaml `ask_afterwards`
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or run}
LOG=data/vast
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:8001 TD_VLLM_CONCURRENCY=2000
export TD_VLLM_READOUT_CONCURRENCY=${TD_VLLM_READOUT_CONCURRENCY:-32}
export PYTHONUNBUFFERED=1   # the stage prints a line per chunk of attempts; let each reach the log as it happens
for i in $(seq 1 8); do
  say "ask-afterwards $STAGE, try $i"
  bin/td python -m td.experiments.m5_ask --stage "$STAGE" > "$LOG/ask_$STAGE.$i.log" 2>&1
  { grep '^chunk ' "$LOG/ask_$STAGE.$i.log" | tail -1
    grep -e 'readouts →' -e 'replies →' -e 'not frozen' "$LOG/ask_$STAGE.$i.log"; } | cut -c1-300
  grep -q 'not frozen' "$LOG/ask_$STAGE.$i.log" && { say "the section is not frozen; nothing sampled"; exit 2; }
  if grep -q 'replies →' "$LOG/ask_$STAGE.$i.log" && ! grep -q "failed\|Traceback\|CapExceeded" "$LOG/ask_$STAGE.$i.log"; then
    say "$STAGE complete on try $i"
    scripts/vast_local.sh charged
    if [ "$STAGE" = run ]; then
      scripts/vast_local.sh stop
      bin/td python -m td.experiments.m5_ask --stage analyze > $LOG/ask_main.analysis.txt 2>/dev/null
      say "analysis written to $LOG/ask_main.analysis.txt"
    fi
    exit 0
  fi
  curl -s --max-time 10 http://127.0.0.1:8001/health > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting 2 min"; sleep 120; }
done
say "NOT COMPLETE after 8 tries"
scripts/vast_local.sh charged
exit 1
