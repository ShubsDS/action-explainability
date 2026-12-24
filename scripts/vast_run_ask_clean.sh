#!/usr/bin/env bash
# Runs LOCALLY: the sampled replies of the asked-afterwards experiment asked again on a clean
# machine (td.experiments.m5_ask_clean, prereg/ask_afterwards_clean.yaml), against the queue on a
# rented machine. Every request of a stage is handed to the queue at once, so the machine never
# waits on this laptop; a stage is resumable (stored rows are free) and is retried while it
# reports failures. Needs `scripts/vast_local.sh tunnel` running for the same machine.
#
#   scripts/vast_run_ask_clean.sh pilot     # the machine's text check, 40 pilot replies, the fused-word scan
#   scripts/vast_run_ask_clean.sh ask       # the 2,578 replies; needs `status: frozen` in the plan and this machine's pilot clean
#
# The machine is named by all three of these, set on every call of scripts/vast_local.sh and of
# this script (the runner records the machine's instance id in every row, and a failed machine
# check stops the machine they name), e.g.
#   export TD_VAST_STATE=data/vast/ask_clean TD_VAST_VLLM_PORT=8050 TD_VAST_RELAY_PORT=8051
# The server must serve the adapter anti_s1_step30 (the default pair of scripts/vast_serve.sh).
#
# pilot: scripts/machine_text_check.py first (plain prose from every model the server lists; if it
#   does not report clean, nothing is sampled), then the pilot's 40 replies, then the fused-word
#   scan of them (`--stage machine_check`). The machine is left running.
# ask: the runner itself refuses unless every prompt is token for token the earlier store's and
#   this machine's pilot is stored and clean. When every reply is stored: the scan again, then the
#   analysis into $TD_VAST_STATE/ask_clean.analysis.txt (it prints a reading only if the scan
#   passes). The machine is left running unless STOP_WHEN_DONE=1.
# A scan above the limit stops the machine (disk kept) and exits 3: its rows are evidence of
# nothing but the fault, and what happens next is the user's decision. So this machine must not be
# one another run is using.
# Exit: 0 done, 1 not complete, 2 usage or plan not frozen, 3 machine not clean, 4 refused.
# Logs: $TD_VAST_STATE/ask_clean_<stage>.<try>.log, ask_clean_machine_check.<stage>.txt
set -u
cd "$(dirname "$0")/.."
STAGE=${1:?pilot or ask}
case "$STAGE" in pilot|ask) ;; *) echo "pilot or ask, not $STAGE"; exit 2 ;; esac
for v in TD_VAST_STATE TD_VAST_VLLM_PORT TD_VAST_RELAY_PORT; do
  [ -n "${!v:-}" ] || { echo "the clean repetition names its machine: set $v (see the top of this script)"; exit 2; }
done
export TD_VAST_STATE TD_VAST_VLLM_PORT TD_VAST_RELAY_PORT          # the runner reads the machine's id from the state folder
LOG=$TD_VAST_STATE
RELAY_PORT=$TD_VAST_RELAY_PORT
POLL=${POLL_SECONDS:-120}
RUN=${TD_ASK_CLEAN_CMD:-bin/td python -m td.experiments.m5_ask_clean}     # a test substitutes these three commands
VAST=${TD_VAST_LOCAL:-scripts/vast_local.sh}
TEXT_CHECK=${TD_TEXT_CHECK_CMD:-bin/td python scripts/machine_text_check.py}
mkdir -p "$LOG"
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
export TD_VLLM_RELAY_URL=http://127.0.0.1:$RELAY_PORT TD_VLLM_URL=http://127.0.0.1:$TD_VAST_VLLM_PORT TD_VLLM_CONCURRENCY=4000
export PYTHONUNBUFFERED=1

# stage <pilot|ask>: run it until it reports every reply stored. 0 complete, 1 not after 8 tries,
# 2 the plan is not frozen, 4 the runner refused (a prompt differs, the machine is unknown, listed
# as faulty, or not shown clean): a refusal is not retried.
stage() {
  local name=$1 i f
  for i in $(seq 1 8); do
    f="$LOG/ask_clean_$name.$i.log"
    say "ask-clean $name, try $i"
    # shellcheck disable=SC2086
    $RUN --stage "$name" > "$f" 2>&1
    grep -e 'replies →' -e '^REFUSED' -e 'not frozen' -e 'on machine' -e 'fused words' "$f" | cut -c1-300
    grep -q 'not frozen' "$f" && { say "the plan is not frozen; nothing sampled"; return 2; }
    grep -q '^REFUSED' "$f" && { say "the runner refused; nothing sent"; return 4; }
    if grep -q 'replies →' "$f" && ! grep -q "failed\|Traceback\|CapExceeded" "$f"; then
      say "$name complete on try $i"; return 0
    fi
    curl -s --max-time 10 "http://127.0.0.1:$RELAY_PORT/health" > /dev/null || { say "queue unreachable (machine stopped or tunnel down); waiting"; sleep "$POLL"; }
  done
  say "$name NOT COMPLETE after 8 tries"; return 1
}

# scan <label>: the fused-word scan of every reply stored so far, machine by machine. Returns the
# runner's status: 3 when THIS machine, or any machine that wrote a main row, is above the limit
# (another machine caught earlier by its own pilot is listed and fails nothing); 2 nothing stored; 0.
scan() {
  local f="$LOG/ask_clean_machine_check.$1.txt" rc
  # shellcheck disable=SC2086
  $RUN --stage machine_check > "$f" 2> /dev/null; rc=$?
  grep -e 'machine ' -e 'MACHINE CHECK' -e 'NOTHING STORED' "$f" | cut -c1-300
  return "$rc"
}

not_clean() {
  say "MACHINE NOT CLEAN ($1): stopping it (disk kept); nothing further is sampled on it without a decision"
  $VAST stop; $VAST charged
  exit 3
}

case "$STAGE" in
  pilot)
    if [ -n "${TD_TEXT_CHECK_CMD:-}" ] || [ -f scripts/machine_text_check.py ]; then
      say "machine text check (plain prose from every model the server lists)"
      # shellcheck disable=SC2086
      $TEXT_CHECK --out "$LOG" > "$LOG/ask_clean_text_check.log" 2>&1; rc=$?
      grep -e 'fused words' -e 'RESULT' -e 'could not' "$LOG/ask_clean_text_check.log" | cut -c1-300
      [ "$rc" -eq 3 ] && not_clean "the plain-prose check"
      [ "$rc" -eq 0 ] || { say "the text check could not run (status $rc); nothing sampled"; exit 1; }
    else
      say "scripts/machine_text_check.py is not here: the pilot's own scan is the only check before the main run"
    fi
    stage pilot; done_rc=$?
    scan pilot; rc=$?                       # also after a stage that did not complete: what is stored is scanned
    [ "$rc" -eq 3 ] && not_clean "the fused-word scan of the pilot's replies"
    [ "$done_rc" -eq 0 ] || { $VAST charged; exit "$done_rc"; }
    [ "$rc" -eq 0 ] || { say "the scan did not run (status $rc)"; $VAST charged; exit 1; }
    say "pilot stored and clean (the machine is left running); the scan is in $LOG/ask_clean_machine_check.pilot.txt"
    $VAST charged
    ;;
  ask)
    stage ask; done_rc=$?
    scan ask; rc=$?                         # also after a stage that stopped or was refused: a faulty machine is not left running
    [ "$rc" -eq 3 ] && not_clean "the fused-word scan of the stored replies"
    [ "$done_rc" -eq 0 ] || { $VAST charged; exit "$done_rc"; }
    [ "$rc" -eq 0 ] || { say "the scan did not run (status $rc); no analysis written"; $VAST charged; exit 1; }
    # shellcheck disable=SC2086
    $RUN --stage analyze > "$LOG/ask_clean.analysis.txt" 2> /dev/null
    say "analysis written to $LOG/ask_clean.analysis.txt (status $?)"
    $VAST charged
    if [ "${STOP_WHEN_DONE:-0}" = 1 ]; then $VAST stop; else say "the machine is left running (STOP_WHEN_DONE is not 1)"; fi
    ;;
esac
