#!/usr/bin/env bash
# Runs ON the rented machine, from its first minutes: stops the machine at a set time whether or
# not anything else was ever started on it. The queue (vast_relay.py) has its own stop, but it
# starts only after setup; on 2026-12-19 two machines ran 60 to 80 minutes with no stop at all.
# Started by `scripts/vast_local.sh guard <stop_at unix time>` straight after `wait`.
#
#   bash vast_guard.sh <stop_at unix time>   # write the time, install the Vast CLI, start the loop detached
#   bash vast_guard.sh loop                  # the loop itself (not called by hand)
#
# The time lives in $WORK/guard_stop_at and is read every minute; `vast_local.sh relay` and
# `vast_local.sh deadline` write it too, so one time governs the guard and the queue. The stop
# uses Vast's machine-scoped key, which can only act on this machine. Results stay on the disk.
set -u
WORK=${WORK:-/workspace/td}
FILE=$WORK/guard_stop_at
LOG=$WORK/guard.log
PID=$WORK/guard.pid
POLL=${GUARD_POLL:-60}
SELF=$(cd "$(dirname "$0")" && pwd)/$(basename "$0")
say() { echo "$(date -u +%Y-%m-%dT%H:%M:%S) $*"; }
when() { date -u -d "@$1" +"%Y-%m-%d %H:%M UTC" 2>/dev/null || date -u -r "$1" +"%Y-%m-%d %H:%M UTC"; }
scoped() { tr '\0' '\n' < /proc/1/environ | sed -n "s/^$1=//p"; }
stop_machine() {
  if [ -n "${GUARD_STOP_CMD:-}" ]; then bash -c "$GUARD_STOP_CMD"; return; fi   # a test's stand-in for the stop
  key=$(scoped CONTAINER_API_KEY)
  "$WORK/venv-guard/bin/vastai" stop instance "$(scoped CONTAINER_ID)" --api-key "$key" 2>&1 | sed "s/$key/<key>/g" | cut -c1-200
}

case "${1:-}" in
  loop)
    echo $$ > "$PID"
    say "guard up: stops the machine at $(when "$(cat "$FILE")")"
    last=$(cat "$FILE")
    while :; do
      at=$(cat "$FILE" 2>/dev/null || echo "$last")
      case "$at" in ''|*[!0-9.]*) at=$last ;; esac          # an unreadable time never moves the stop
      [ "$at" != "$last" ] && { say "stop moved to $(when "${at%.*}")"; last=$at; }
      if [ "$(date +%s)" -ge "${at%.*}" ]; then
        say "STOPPING THE MACHINE: the guard's time is reached"
        stop_machine
        sleep "${GUARD_RETRY:-600}"                          # if the stop did not take, try again
      else
        sleep "$POLL"
      fi
    done
    ;;
  ''|*[!0-9]*)
    echo "usage: $0 <stop_at unix time>"; exit 2
    ;;
  *)
    [ "$1" -gt "$(date +%s)" ] || { echo "the stop time $1 is not in the future"; exit 2; }
    mkdir -p "$WORK"
    if [ -z "${GUARD_STOP_CMD:-}" ]; then
      [ -n "$(scoped CONTAINER_API_KEY)" ] && [ -n "$(scoped CONTAINER_ID)" ] \
        || { echo "NO machine-scoped credentials on this machine: the guard could not stop it. Not started."; exit 1; }
      if [ ! -x "$WORK/venv-guard/bin/vastai" ]; then
        command -v curl > /dev/null || { apt-get update -qq; apt-get install -y -qq curl > /dev/null; }
        export PATH="$HOME/.local/bin:$PATH"
        command -v uv > /dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh > /dev/null 2>&1
        uv venv --quiet --python 3.12 "$WORK/venv-guard" && uv pip install --quiet --python "$WORK/venv-guard/bin/python" vastai
      fi
      [ -x "$WORK/venv-guard/bin/vastai" ] || { echo "the Vast CLI did not install: the guard could not stop the machine. Not started."; exit 1; }
    fi
    echo "$1" > "$FILE"
    if [ -f "$PID" ] && kill -0 "$(cat "$PID")" 2> /dev/null; then
      echo "guard already running; its time is now $(when "$1")"
    else
      if command -v setsid > /dev/null; then setsid nohup bash "$SELF" loop >> "$LOG" 2>&1 < /dev/null &
      else nohup bash "$SELF" loop >> "$LOG" 2>&1 < /dev/null & fi
      disown
      sleep 2
      [ -f "$PID" ] && kill -0 "$(cat "$PID")" 2> /dev/null || { echo "THE GUARD DID NOT START"; tail -3 "$LOG"; exit 1; }
      tail -1 "$LOG"
    fi
    ;;
esac
