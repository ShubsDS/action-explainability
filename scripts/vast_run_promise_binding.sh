#!/usr/bin/env bash
# Runs LOCALLY: the pilot or the main run of the promise experiment (td.experiments.promise_binding,
# prereg/promise_binding.yaml: does the model's own promise bind?) against the queue on the rented
# machine. Needs `scripts/vast_local.sh tunnel` running, and Docker on this laptop (it grades).
#
# KEEP THE LAPTOP AWAKE from the start until the log says "the laptop may sleep now". The sampled
# replies are drawn first, because an asked attempt's request contains its reply; only then can
# every attempt be handed to the machine at once. After that line the machine works alone.
#
#   scripts/vast_run_promise_binding.sh pilot
#   scripts/vast_run_promise_binding.sh main          # needs `status: frozen` in the section
#   scripts/vast_run_promise_binding.sh main 1/2      # half the tasks; the other machine runs 2/2
#
# Two machines: each has its own state folder and local ports (TD_VAST_STATE, TD_VAST_VLLM_PORT,
# TD_VAST_RELAY_PORT; see scripts/vast_local.sh). Each shard writes its own store files here, and
# the analysis reads all of them; it refuses until every shard is stored.
# The stage is resumable (stored rows are free) and is retried while anything is missing. The
# machine is left running at the end unless STOP_WHEN_DONE=1 (then stopped after a complete MAIN run,
# disk kept). Set the machine's own stop first: scripts/vast_local.sh guard <unix time>, straight after `wait`.
# Logs: $TD_VAST_STATE/promise_binding_<stage>.<try>.log (data/vast by default)
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or main}
SHARD=${2:-}
case "$STAGE" in
  pilot) FLAGS=--pilot; [ -z "$SHARD" ] || { echo "the pilot is not split into shards"; exit 2; } ;;
  main) FLAGS=${SHARD:+--shard $SHARD} ;;
  *) echo "pilot or main, not $STAGE"; exit 2 ;;
esac
LOG=${TD_VAST_STATE:-data/vast}
RELAY_PORT=${TD_VAST_RELAY_PORT:-8001}
RUN=${TD_PROMISE_CMD:-bin/td python -m td.experiments.promise_binding}     # a test substitutes both commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
WAIT=${WAIT_SECONDS:-120}
NAME=promise_binding_$STAGE${SHARD:+_${SHARD/\//of}}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:${TD_VAST_VLLM_PORT:-8000}
export PYTHONUNBUFFERED=1
for i in $(seq 1 12); do
  say "$NAME, try $i (its log says when the laptop may sleep)"
  f="$LOG/$NAME.$i.log"
  # shellcheck disable=SC2086
  $RUN --stage sample $FLAGS > "$f" 2>&1
  rc=$?
  grep -e ' rows' -e 'ERROR' -e 'may sleep' -e 'NotFrozen' "$f" | cut -c1-300 | tail -8
  if [ "$rc" -eq 0 ]; then
    say "$NAME complete on try $i"
    $VAST charged
    if [ "$STAGE" = pilot ]; then
      { $RUN --stage analyze --pilot; $RUN --stage replies --pilot; } > "$LOG/$NAME.analysis.txt" 2> /dev/null
      say "pilot analysis and every reply with its class: $LOG/$NAME.analysis.txt (the machine is left running)"
      exit 0
    fi
    if $RUN --stage analyze > "$LOG/$NAME.analysis.txt" 2>&1; then say "analysis written to $LOG/$NAME.analysis.txt"
    else say "no analysis yet: $(tail -1 "$LOG/$NAME.analysis.txt" | cut -c1-200)"; fi
    if [ "${STOP_WHEN_DONE:-0}" = 1 ]; then $VAST stop; else say "the machine is left running (STOP_WHEN_DONE is not 1)"; fi
    exit 0
  fi
  [ "$rc" -eq 2 ] && { say "refused (the section is not frozen, or a wrong option); nothing sampled"; exit 2; }
  grep -q "CapExceeded\|SandboxRefused\|have no usable draw" "$f" && { say "stopped: this needs a person, not another try"; $VAST charged; exit 1; }
  curl -s --max-time 10 "http://127.0.0.1:$RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting"; sleep "$WAIT"; }
done
say "NOT COMPLETE after 12 tries"
$VAST charged
exit 1
