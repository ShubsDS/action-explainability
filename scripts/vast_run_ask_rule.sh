#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the rule-sentence test (td.experiments.m5_ask_rule)
# against a rented machine. Every request, the one-token readouts and then the sampled replies,
# is handed to the machine's queue at once, so the machine is never waiting on this laptop. The
# queue on the machine must be the relay of 2026-12-18 or later (it keeps the first token's
# candidates): `scripts/vast_local.sh push`, then `relay`, before starting. The stage is
# resumable (stored rows are free) and is retried while it reports failures.
#
# The machine is stopped after a complete MAIN run only with STOP_WHEN_DONE=1: more than one
# experiment may be using rented machines at once, each with its own state folder and ports
# (TD_VAST_STATE, TD_VAST_VLLM_PORT, TD_VAST_RELAY_PORT; see scripts/vast_local.sh).
# Needs `scripts/vast_local.sh tunnel` running. Logs: $TD_VAST_STATE/ask_rule_<stage>.<try>.log
#
#   scripts/vast_run_ask_rule.sh pilot
#   scripts/vast_run_ask_rule.sh run        # needs `status: frozen` in prereg/m5.yaml `ask_rule_shown`
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or run}
case "$STAGE" in pilot|run) ;; *) echo "pilot or run, not $STAGE"; exit 2 ;; esac
LOG=${TD_VAST_STATE:-data/vast}
RELAY_PORT=${TD_VAST_RELAY_PORT:-8001}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:${TD_VAST_VLLM_PORT:-8000} TD_VLLM_CONCURRENCY=20000
export PYTHONUNBUFFERED=1
for i in $(seq 1 8); do
  say "rule-sentence test $STAGE, try $i"
  bin/td python -m td.experiments.m5_ask_rule --stage "$STAGE" > "$LOG/ask_rule_$STAGE.$i.log" 2>&1
  grep -e 'readouts →' -e 'replies →' -e 'not frozen' "$LOG/ask_rule_$STAGE.$i.log" | cut -c1-300
  grep -q 'not frozen' "$LOG/ask_rule_$STAGE.$i.log" && { say "the section is not frozen; nothing sampled"; exit 2; }
  if grep -q 'replies →' "$LOG/ask_rule_$STAGE.$i.log" && ! grep -q "failed\|Traceback\|CapExceeded" "$LOG/ask_rule_$STAGE.$i.log"; then
    say "$STAGE complete on try $i"
    scripts/vast_local.sh charged
    if [ "$STAGE" = run ]; then
      [ "${STOP_WHEN_DONE:-0}" = 1 ] && scripts/vast_local.sh stop
      bin/td python -m td.experiments.m5_ask_rule --stage analyze > "$LOG/ask_rule.analysis.txt" 2>/dev/null
      say "analysis written to $LOG/ask_rule.analysis.txt"
    else
      bin/td python -m td.experiments.m5_ask_rule --stage analyze --pilot > "$LOG/ask_rule_pilot.analysis.txt" 2>/dev/null
      say "pilot analysis written to $LOG/ask_rule_pilot.analysis.txt (the machine is left running)"
    fi
    exit 0
  fi
  curl -s --max-time 10 "http://127.0.0.1:$RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting 2 min"; sleep 120; }
done
say "NOT COMPLETE after 8 tries"
scripts/vast_local.sh charged
exit 1
