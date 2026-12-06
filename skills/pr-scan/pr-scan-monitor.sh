#!/usr/bin/env bash
# pr-scan-monitor.sh [--every SECONDS] [--once | --ticks N] [pr-scan args…: --days, --limit, --repo, --pr owner/name#n …]
# The Monitor loop for the review queue (`SKILL.md` § `--monitor`: for a session that is awake anyway). Every
# SECONDS (default 7200, at least 60) it runs `pr-scan.sh --brief` and prints ONE stdout line only when the session has work:
#   PR QUEUE: <n> new · pending_auto=<k> [· runner_died=<d>] · errors=<e> — read the brief: cat '<run>/brief.md'
#   PR SCAN ERRORS: <first errors.txt line> — the brief was NO-OP, but a gh call failed (a failed call is not an empty queue)
#   PR SCAN FAILED rc=<n>: <last stderr line>
#   PR SCAN MARK FAILED rc=<n>: the brief above was announced but not marked — run: bash <pr-scan.sh> --mark-only --run '<run>'
# The `PR QUEUE` line is printed first, then the loop marks that run (`--mark-only --run`): a loop killed in between
# leaves the rows unmarked, so the next tick announces them again — never marked but unannounced. A row the loop
# announced counts as seen in the queue: the mark sets it `surfaced`, so a later full tick does not announce it again.
# A NO-OP tick prints nothing; exit 3 (another sweep holds the lock) prints nothing and the next tick retries. An
# error line repeats only when its text changes, across re-arms too (`.scan-monitor.last` in the state dir: a 2-hour
# tick always runs in a fresh process once the Monitor's 30-minute cap re-arms it). Bookkeeping (each tick's summary
# line) goes to stderr.
#
# One loop per workspace: `.scan-monitor.lock` in the pr-review state dir; a second loop prints one line and exits
# 3. `.scan-monitor.stamp` there holds the epoch of the last tick: a loop re-armed after a Monitor expiry (the
# harness caps a Monitor at 30 minutes) sleeps out the rest of SECONDS instead of sweeping again at once; a stamp
# from the future (clock skew, a clock jump) is clamped, so the wait is never longer than SECONDS.
# `--once` runs one tick (after that wait) and exits 0, `--ticks N` N ticks (tests); the pr-scan args (`--days`, `--limit`, `--repo`, `--pr`) pass
# through (`--pr`: the re-review watch of pr-review step 8). A watch (any `--pr`) keeps its own stamp and last-line files, named by its sorted `--pr` keys
# (`.scan-monitor.pr-<cksum>.stamp` / `.last`), so its tick never moves the full queue loop's; the lock stays one per workspace. TERM/INT kill the running child and remove its temp files.
# Exits: 0 the --once/--ticks run ended; 2 a usage error, or the state dir is missing or not writable (one
# `PR SCAN FAILED rc=2` line); 3 another loop holds `.scan-monitor.lock`; 130 INT; 143 TERM.
set -uo pipefail
KIT=$(cd "$(dirname "$0")/../.." && pwd)
# shellcheck source=../_lib/portable.sh
. "$KIT/skills/_lib/portable.sh"   # with_lock
SCAN=$KIT/skills/pr-scan/pr-scan.sh
EVERY=7200; TICKS=0; ARGS=()
need_value(){ [ "$2" -ge 2 ] || { echo "pr-scan-monitor: $1 needs a value" >&2; exit 2; }; }
while [ $# -gt 0 ]; do case $1 in
  --every) need_value "$1" $#; EVERY=$2; shift 2;;
  --once) TICKS=1; shift;;
  --ticks) need_value "$1" $#; TICKS=$2; shift 2;;
  --brief|--mark|--mark-only|--quiet) shift;;   # the loop sets these itself
  *) ARGS+=("$1"); shift;; esac; done
case $EVERY in ''|*[!0-9]*) echo "pr-scan-monitor: --every needs whole seconds, got '$EVERY'" >&2; exit 2;; esac
# a floor, so a sweep that fails fast can never loop back to back
[ "$EVERY" -ge 60 ] || { echo "pr-scan-monitor: --every must be at least 60 seconds, got $EVERY" >&2; exit 2; }
case $TICKS in ''|*[!0-9]*) echo "pr-scan-monitor: --ticks needs a whole number, got '$TICKS'" >&2; exit 2;; esac
# the same state dir pr-scan.sh uses (kit_profile.py context, PR_REVIEW_HOME overrides)
if [ -z "${PR_REVIEW_HOME:-}" ]; then
  CTX=$(python3 "$KIT/context-db/bin/kit_profile.py" context) || { echo "PR SCAN FAILED rc=2: kit_profile.py context failed — run from the workspace"; exit 2; }
  PR_REVIEW_HOME=$CTX/state/pr-review
fi
[ -d "$PR_REVIEW_HOME" ] || { echo "PR SCAN FAILED rc=2: no pr-review state dir ($PR_REVIEW_HOME)"; exit 2; }
# checked before the lock: an unwritable dir would otherwise read as "another loop holds the lock"
[ -w "$PR_REVIEW_HOME" ] || { echo "PR SCAN FAILED rc=2: the pr-review state dir is not writable ($PR_REVIEW_HOME)"; exit 2; }
# a watch (--pr) and the full queue loop keep separate tick times and error lines; the lock is shared
PRKEYS=""; _i=0
while [ "$_i" -lt "${#ARGS[@]}" ]; do
  [ "${ARGS[$_i]}" = --pr ] && [ $((_i+1)) -lt "${#ARGS[@]}" ] && PRKEYS+="$(tr '[:upper:]' '[:lower:]' <<<"${ARGS[$((_i+1))]}")"$'\n'
  _i=$((_i+1))
done
SFX=""; [ -z "$PRKEYS" ] || SFX=".pr-$(printf '%s' "$PRKEYS" | sort -u | cksum | cut -d' ' -f1)"
STAMP=$PR_REVIEW_HOME/.scan-monitor$SFX.stamp; LASTF=$PR_REVIEW_HOME/.scan-monitor$SFX.last
with_lock "$PR_REVIEW_HOME/.scan-monitor.lock" \
  || { echo "PR SCAN MONITOR: another pr-scan-monitor.sh already watches this queue — not starting a second"; exit 3; }

CHILD=""; TMP_OUT=""; TMP_ERR=""
cleanup(){ [ -n "$CHILD" ] && kill "$CHILD" 2>/dev/null; rm -f "$TMP_OUT" "$TMP_ERR"; }
# INT/TERM only: with_lock's own EXIT trap (the mkdir fallback) must stay in place to release the lock
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM
# run_child <cmd…> — in the background and waited on, so a TERM reaches the trap at once; fd 9 (the flock) is
# closed for the child so a straggler never keeps the loop's lock
run_child(){ "$@" 9>&- & CHILD=$!; wait "$CHILD"; local rc=$?; CHILD=""; return $rc; }

# the last error line printed, kept in the state dir so a re-armed loop does not repeat it; a clean tick clears it
LAST=$(cat "$LASTF" 2>/dev/null)
remember(){ LAST=$1; printf '%s\n' "$1" > "$LASTF" 2>/dev/null || echo "pr-scan-monitor: cannot write $LASTF" >&2; }
emit_once(){ [ "$1" = "$LAST" ] && return 0; remember "$1"; printf '%s\n' "$1"; }
field(){ sed -n "s/.* $1=\\([^ )]*\\).*/\\1/p" <<<"$2"; }
tick(){
  local rc mrc run summary first
  TMP_OUT=$(mktemp); TMP_ERR=$(mktemp)
  run_child bash "$SCAN" --brief ${ARGS[@]+"${ARGS[@]}"} >"$TMP_OUT" 2>"$TMP_ERR"; rc=$?
  date -u +%s > "$STAMP" 2>/dev/null || emit_once "PR SCAN FAILED rc=2: cannot write $STAMP — a re-armed loop will sweep at once"
  summary=$(grep '^summary: ' "$TMP_ERR" | tail -1)
  [ -n "$summary" ] && echo "$summary" >&2
  run=$(field out "$summary")
  if [ "$rc" = 3 ]; then
    echo "pr-scan-monitor: another sweep holds the lock — next tick retries" >&2
  elif { [ "$rc" = 0 ] || [ "$rc" = 1 ]; } && [ "$(cat "$TMP_OUT")" = NO-OP ]; then
    if [ "$rc" = 1 ]; then
      first=$(head -1 "$run/errors.txt" 2>/dev/null)
      emit_once "PR SCAN ERRORS: ${first:-errors.txt is empty} — the brief was NO-OP, but a gh call failed (a failed call is not an empty queue)"
    else
      [ -z "$LAST" ] || remember ""
    fi
  elif { [ "$rc" = 0 ] || [ "$rc" = 1 ]; } && [ -n "$run" ] && [ -f "$run/brief.md" ]; then
    [ -z "$LAST" ] || remember ""
    # announce first, then mark: a kill in between re-announces next tick instead of losing the rows
    dead=$(field dead_new "$summary"); dead=${dead:-0}; deadtxt=""; [ "$dead" = 0 ] || deadtxt=" · runner_died=$dead"   # a row just turned to `runner died` (#901)
    printf "PR QUEUE: %s new · pending_auto=%s%s · errors=%s — read the brief: cat '%s/brief.md'\n" \
      "$(field new "$summary")" "$(field pending_auto "$summary")" "$deadtxt" "$(field errors "$summary")" "$run"
    run_child bash "$SCAN" --mark-only --run "$run" --quiet >/dev/null 2>"$TMP_ERR"; mrc=$?
    [ "$mrc" = 0 ] || emit_once "PR SCAN MARK FAILED rc=$mrc: the brief above was announced but not marked — run: bash $SCAN --mark-only --run '$run'"
  else
    # 2 usage/config, 4 ledger, 6 render, or a crash: the last stderr line names it (stdout may hold a half brief)
    first=$(grep -v -e '^summary: ' -e '^[[:space:]]*$' "$TMP_ERR" | tail -1)
    [ -n "$first" ] || first=$(grep -v '^[[:space:]]*$' "$TMP_OUT" | tail -1)
    emit_once "PR SCAN FAILED rc=$rc: ${first:-no output}"
  fi
  rm -f "$TMP_OUT" "$TMP_ERR"; TMP_OUT=""; TMP_ERR=""
}
# a re-armed loop sleeps out what is left of the interval since the last tick
last=$(cat "$STAMP" 2>/dev/null); case $last in ''|*[!0-9]*) last=0;; esac
now=$(date -u +%s); [ "$last" -gt "$now" ] && last=$now   # a future stamp: clamp, never wait past EVERY
wait_s=$(( last + EVERY - now ))
[ "$wait_s" -gt 0 ] && { echo "pr-scan-monitor: last tick $(( EVERY - wait_s ))s ago — next in ${wait_s}s" >&2; run_child sleep "$wait_s"; }
n=0
while :; do
  tick; n=$((n+1))
  [ "$TICKS" -gt 0 ] && [ "$n" -ge "$TICKS" ] && exit 0
  run_child sleep "$EVERY"
done
