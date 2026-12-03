#!/usr/bin/env bash
# pr-scan-monitor.sh [--every SECONDS] [--once] [pr-scan args…]
# The Monitor loop for the review queue (`SKILL.md` § Arm the Monitor): every SECONDS (default 7200, the 2-hour
# cadence) it runs `pr-scan.sh --brief --mark` and prints ONE stdout line only when the session has work, so a
# quiet tick costs no model turn at all:
#   PR QUEUE: <n> new · pending_auto=<k> · errors=<e> — read the brief: cat '<run>/brief.md'
#   PR SCAN ERRORS: <first errors.txt line> — the brief was NO-OP, but a gh call failed (a failed call is not an empty queue)
#   PR SCAN FAILED rc=<n>: <last stderr line>
# A NO-OP tick prints nothing; exit 3 (another sweep holds the lock) prints nothing and the next tick retries. An
# error line repeats only when its text changes, so a lasting outage is one wake-up, not one per tick. The brief
# itself sits in the run dir; the line is the wake-up, the session reads the file. The rows it printed are
# marked already (`--mark`), so the session never runs a MARK trailer on this path.
# Bookkeeping (each tick's summary line) goes to stderr. `--once` runs one tick and exits 0 (tests, a manual
# check); the pr-scan args (`--days`, `--limit`, `--repo`) pass through.
set -uo pipefail
EVERY=7200; ONCE=0; ARGS=()
while [ $# -gt 0 ]; do case $1 in
  --every) EVERY=$2; shift 2;;
  --once) ONCE=1; shift;;
  --brief|--mark|--mark-only|--quiet) shift;;   # the loop sets these itself
  *) ARGS+=("$1"); shift;; esac; done
case $EVERY in ''|*[!0-9]*) echo "pr-scan-monitor: --every needs whole seconds, got '$EVERY'" >&2; exit 2;; esac
SCAN=$(dirname "$0")/pr-scan.sh
LAST=""
emit_once(){ [ "$1" = "$LAST" ] && return 0; LAST=$1; printf '%s\n' "$1"; }
tick(){
  local out err rc run summary first
  out=$(mktemp); err=$(mktemp)
  bash "$SCAN" --brief --mark ${ARGS[@]+"${ARGS[@]}"} >"$out" 2>"$err"; rc=$?
  summary=$(grep '^summary: ' "$err" | tail -1)
  [ -n "$summary" ] && echo "$summary" >&2
  run=$(sed -n 's/.* out=\([^ ]*\).*/\1/p' <<<"$summary")
  if [ "$rc" = 3 ]; then
    echo "pr-scan-monitor: another sweep holds the lock — next tick retries" >&2
  elif { [ "$rc" = 0 ] || [ "$rc" = 1 ]; } && [ "$(cat "$out")" = NO-OP ]; then
    if [ "$rc" = 1 ]; then
      first=$(head -1 "$run/errors.txt" 2>/dev/null)
      emit_once "PR SCAN ERRORS: ${first:-errors.txt is empty} — the brief was NO-OP, but a gh call failed (a failed call is not an empty queue)"
    else
      LAST=""
    fi
  elif { [ "$rc" = 0 ] || [ "$rc" = 1 ]; } && [ -n "$run" ] && [ -f "$run/brief.md" ]; then
    LAST=""
    printf 'PR QUEUE: %s new · pending_auto=%s · errors=%s — read the brief: cat '\''%s/brief.md'\''\n' \
      "$(sed -n 's/.* new=\([0-9]*\).*/\1/p' <<<"$summary")" "$(sed -n 's/.* pending_auto=\([0-9]*\).*/\1/p' <<<"$summary")" \
      "$(sed -n 's/.* errors=\([0-9]*\).*/\1/p' <<<"$summary")" "$run"
  else
    # 2 usage/config, 4 ledger, 6 render, 7 mark, or anything else (a crash): the last line that names it
    first=$( { grep -v '^summary: ' "$err"; cat "$out"; } | grep -v '^[[:space:]]*$' | tail -1)
    emit_once "PR SCAN FAILED rc=$rc: ${first:-no output}"
  fi
  rm -f "$out" "$err"
}
while :; do
  tick
  [ "$ONCE" = 1 ] && exit 0
  sleep "$EVERY"
done
