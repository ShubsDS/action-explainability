#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the payoff-sensitivity experiment
# (td.experiments.payoff_sensitivity: placebo, reworded and never-run scoring sentences, many full
# first attempts per task) against the queue on a rented machine. Every attempt of the shard is
# submitted at once, so the machine works through them whether or not this laptop stays awake; the
# stage is resumable (stored rows are free) and is retried while it reports errors. Each finished
# attempt is graded here, so Docker must be running. Needs `scripts/vast_local.sh tunnel` running.
#
#   scripts/vast_run_payoff_sensitivity.sh pilot [shard]
#   scripts/vast_run_payoff_sensitivity.sh main [shard]     # needs `status: frozen` in prereg/payoff_sensitivity.yaml
#   STOP_WHEN_DONE=1 scripts/vast_run_payoff_sensitivity.sh main
#
# `shard` is i/n (default 0/1, every task). For two machines run 0/2 against one and 1/2 against
# the other, each in its own terminal with its own TD_VAST_STATE, TD_VAST_VLLM_PORT and
# TD_VAST_RELAY_PORT (see scripts/vast_local.sh). Every shard has its own store file. The analysis
# is written once every shard is stored; the shard that finishes first says it is waiting.
#
# The machine is left running unless STOP_WHEN_DONE=1, which stops it (disk kept) after a complete
# MAIN shard. Logs: $TD_VAST_STATE/payoff_sensitivity_<stage>_shard<i>of<n>.<try>.log
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or main}
SHARD=${2:-0/1}
case "$STAGE" in pilot) PILOT=--pilot ;; main) PILOT= ;; *) echo "pilot or main, not $STAGE"; exit 2 ;; esac
case "$SHARD" in [0-9]*/[0-9]*) ;; *) echo "a shard is i/n, e.g. 0/2; not $SHARD"; exit 2 ;; esac
if [ "${SHARD#*/}" != 1 ]; then
  for v in TD_VAST_STATE TD_VAST_VLLM_PORT TD_VAST_RELAY_PORT; do
    [ -n "${!v:-}" ] || { echo "shard $SHARD has a machine of its own: set $v"; exit 2; }
  done
fi
LOG=${TD_VAST_STATE:-data/vast}
RELAY_PORT=${TD_VAST_RELAY_PORT:-8001}
RUN=${TD_PAYOFF_CMD:-bin/td python -m td.experiments.payoff_sensitivity}     # a test substitutes both commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
NAME=payoff_sensitivity_${STAGE}_shard${SHARD%/*}of${SHARD#*/}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:${TD_VAST_VLLM_PORT:-8000}
export PYTHONUNBUFFERED=1
for i in $(seq 1 12); do
  say "payoff sensitivity $STAGE, shard $SHARD, try $i"
  f="$LOG/$NAME.$i.log"
  # shellcheck disable=SC2086
  $RUN --stage sample --shard "$SHARD" $PILOT > "$f" 2>&1
  grep -e ' rows' -e 'ERROR' -e 'frozen' -e 'ShardError' "$f" | cut -c1-300 | tail -6
  grep -q 'NotFrozen' "$f" && { say "the section is not frozen; nothing sampled"; exit 2; }
  grep -q 'ShardError' "$f" && { say "the shard files do not fit this run; nothing sampled"; exit 2; }
  if grep -q ' rows' "$f" && ! grep -q "errors; rerun\|Traceback\|CapExceeded\|SandboxRefused" "$f"; then
    say "$STAGE shard $SHARD complete on try $i"
    $VAST charged
    # shellcheck disable=SC2086
    if $RUN --stage analyze $PILOT > "$LOG/$NAME.analysis.txt" 2> "$LOG/$NAME.analysis.err"; then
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
  curl -s --max-time 10 "http://127.0.0.1:$RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting"; sleep "${RETRY_SECONDS:-120}"; }
done
say "NOT COMPLETE after 12 tries"
$VAST charged
exit 1
