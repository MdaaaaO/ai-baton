#!/usr/bin/env bash
# heartbeat.sh <session-name> ["<working on>"] [interval-seconds]
#
# Zero-model-turn heartbeat for the live session registry (.context/SESSION_INDEX.md).
# Run it ONCE from the owning Claude session as a plain Bash tool call:
#     bash $BATON/skills/session-register/heartbeat.sh <name> "<focus>"
# It resolves the owning `claude` process from its own ancestry, then re-executes itself detached
# (skills/_lib/portable.sh's detach — the Bash tool kills its process group after ~10 min otherwise) and returns.
# The detached copy touches the registry row every INTERVAL (default 6h) while that claude process
# is alive, checks liveness every 60 s, and marks the row `ended` the minute the session is gone —
# so a heartbeat never outlives its session and the registry never lies about liveness.
#
# Every touch also refreshes the row's `stats:` line (turns, context, tokens, rough spend, PRs /
# tickets / sign jobs / drafts) from the session's transcript — session.py derives it via
# session_stats.py from $CLAUDE_CODE_SESSION_ID, which this script captures from the Bash tool's
# environment and hands to the detached copy explicitly. The final `session-end` on session death
# writes the `## Session stats` block into the session file and a row into sessions/_ledger.md,
# so even a session that never ran session-handoff leaves its numbers behind.
# After every touch, and after that final session-end, it runs `make mission-build`: the private mission-control
# page follows the registry — a local file, zero model turns, never a publish. A failed build never stops the
# beat (`|| true`). Everything it prints lands in the log: one `mission:` line on a good tick; on a leak hit one
# line per hit, a summary line and make's Error line, all of them again on every tick until the source doc is fixed.
# Every minute it also frees its own lane's expired leases (lease.py expire) and logs the RELEASE line owed.
# Once a day (session.sweep_hours, default 24; null turns it off) the same minute tick runs the zombie sweep
# (`zombie-sweep.sh --kill`, unchanged kill rules): one machine-wide stamp `zombie-sweep.stamp` and lock
# `zombie-sweep.lock` beside the logs, so loops due at the same moment sweep once. The sweep runs in the background
# under a timeout where the host has one, each output line lands in this log prefixed `sweep:`, and a sweep that
# fails or hangs never stops the beat. It passes `--min-ended-minutes 30`, so a session whose row ended under 30 minutes
# ago (still closing out its handoff) is spared; this loop's own owner is a kill target like any other once all its
# rows ended — the loop is detached, so the sweep's ancestry guard does not cover it.
# Log/pidfile: $TMPDIR/ai-baton-<uid>/heartbeat-<key>.{log,pid} where <key> is $CLAUDE_CODE_SESSION_ID
# when the harness set one, else the session NAME. Keying on the session id — not the name alone —
# means two live sessions that end up registered under the same NAME (a naming accident, not something
# this script enforces) still get independent heartbeats instead of one treating the other's pidfile
# as its own. A second start is a no-op for the same key, and for the same NAME and owner process under
# any other key: a loop started under the bare name by an older kit, or under an earlier session id, is
# still this session's loop (each loop's log names its owner in its start line). Namespaced under TMPDIR
# (a per-user dir on macOS already; `ai-baton-<uid>` makes it one on Linux too, where TMPDIR is usually
# unset and bare /tmp is shared between users).
TZ_DEFAULT=$(python3 "$(dirname "$0")/../../context-db/bin/kit_profile.py" tz 2>/dev/null || echo UTC)  # identity-aware: plugin option, else WORKSPACE_TZ, else the store
set -u
NAME=${1:?usage: heartbeat.sh <session-name> ["<working on>"] [interval-seconds]}
WORKING=${2:-}
INTERVAL=${3:-21600}
KITDIR=$(cd "$(dirname "$0")/../.." && pwd)  # the kit itself: a .claude/ clone or the plugin root (#3)
# shellcheck source=../_lib/portable.sh
. "$KITDIR/skills/_lib/portable.sh"  # detach — GNU/Linux and macOS/BSD (no setsid) alike
mk() { make -s -C "$KITDIR/context-db" "$@"; }
BATON_TMP="${TMPDIR:-/tmp}/ai-baton-$(id -u 2>/dev/null || echo 0)"
mkdir -p "$BATON_TMP" 2>/dev/null
SWEEP_STAMP="$BATON_TMP/zombie-sweep.stamp"
SWEEP_LOCK="$BATON_TMP/zombie-sweep.lock"
SWEEP_SCRIPT=${HEARTBEAT_SWEEP_SCRIPT:-$KITDIR/skills/session-register/zombie-sweep.sh}  # a test stubs it

# sweep_tick — once per minute: run the scheduled zombie sweep when the stamp is missing or older than
# session.sweep_hours. Never blocks and never fails the caller.
sweep_tick() {
  hours=$(python3 -I -c "import sys; sys.path.insert(0, sys.argv[1]); import kit_profile as k; print(k.get('session.sweep_hours', 'unset'))" \
    "$KITDIR/context-db/bin" 2>/dev/null) || return 0
  case "$hours" in unset) hours=24;; None|''|*[!0-9.]*) return 0;; esac
  secs=$(awk -v h="$hours" 'BEGIN { printf "%d", h * 3600 }' 2>/dev/null) || return 0
  [ "${secs:-0}" -gt 0 ] || return 0
  last=$(cat "$SWEEP_STAMP" 2>/dev/null)
  case "$last" in ''|*[!0-9]*) last=0;; esac
  [ $(( $(date +%s) - last )) -ge "$secs" ] || return 0
  (
    with_lock "$SWEEP_LOCK" || exit 0
    last=$(cat "$SWEEP_STAMP" 2>/dev/null)   # re-check under the lock: another loop may have just swept
    case "$last" in ''|*[!0-9]*) last=0;; esac
    [ $(( $(date +%s) - last )) -ge "$secs" ] || exit 0
    date +%s > "$SWEEP_STAMP"                # stamp first: a failing or hanging sweep is not retried every minute
    tmo=""; command -v timeout >/dev/null 2>&1 && tmo="timeout 600"
    command -v gtimeout >/dev/null 2>&1 && [ -z "$tmo" ] && tmo="gtimeout 600"
    # shellcheck disable=SC2086
    $tmo bash "$SWEEP_SCRIPT" --kill --min-ended-minutes 30 --caller heartbeat 2>&1 | sed 's/^/sweep: /'
    exit 0
  ) </dev/null &
  return 0
}
SESSION_ID=${CLAUDE_CODE_SESSION_ID:-}
KEY=${SESSION_ID:-$NAME}
LOG="$BATON_TMP/heartbeat-$KEY.log"
PIDFILE="$BATON_TMP/heartbeat-$KEY.pid"

if [ -z "${HEARTBEAT_DETACHED:-}" ]; then
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "heartbeat for $NAME already running (pid $(cat "$PIDFILE"))"; exit 0
  fi
  # Walk up from this shell to the claude process that owns the session — the desktop app's binary
  # reports a bare version string (e.g. 2.1.281) as its own comm, the same shape kit_profile.py's own
  # owner walk already accepts.
  p=$$; CLAUDE_PID=""
  while [ -n "$p" ] && [ "$p" != "0" ] && [ "$p" != "1" ]; do
    c=$(ps -o comm= -p "$p" 2>/dev/null | tr -d ' ')   # comm only — never cmd/aux (argv leaks tokens)
    case "$c" in claude|node|[0-9]*.[0-9]*.[0-9]*) CLAUDE_PID=$p; break;; esac
    p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' ')
  done
  [ -n "$CLAUDE_PID" ] || { echo "heartbeat: could not find the owning claude process" >&2; exit 1; }
  # The same owner may already run a loop for NAME under another key (the bare name, an earlier session
  # id). Its log's last start line names the owner: same NAME and same owner means that loop is ours.
  for pf in "$BATON_TMP"/heartbeat-*.pid; do
    [ -f "$pf" ] || continue
    other=$(cat "$pf" 2>/dev/null)
    case "$other" in ''|*[!0-9]*) continue;; esac
    kill -0 "$other" 2>/dev/null || continue
    last=$(grep -F ' start name=' "${pf%.pid}.log" 2>/dev/null | tail -n 1)
    case "$last" in
      *" start name=$NAME owner=$CLAUDE_PID interval="*)
        echo "heartbeat for $NAME already running (pid $other, same owner, ${pf##*/})"; exit 0;;
    esac
  done
  [ -n "$SESSION_ID" ] || echo "heartbeat: CLAUDE_CODE_SESSION_ID unset — the row will carry no stats" >&2
  export HEARTBEAT_DETACHED=1 CLAUDE_PID CLAUDE_CODE_SESSION_ID="$SESSION_ID"
  detach "$LOG" bash "$0" "$NAME" "$WORKING" "$INTERVAL"
  echo "heartbeat for $NAME started (owner claude pid $CLAUDE_PID, every ${INTERVAL}s, stats ${SESSION_ID:+on}${SESSION_ID:-off}, log $LOG)"
  exit 0
fi

echo "$$" > "$PIDFILE"
# The loop outlives the folder it was started from (a clone, a worktree) and takes nothing from it: it runs in `/`, with
# the folder the store is resolved from fixed first.
export CLAUDE_PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$PWD}"
cd / || exit 1
echo "$(TZ="$TZ_DEFAULT" date +'%Y-%m-%d %I:%M %p %Z') start name=$NAME owner=$CLAUDE_PID interval=$INTERVAL session=${SESSION_ID:-none}"
first=1
while kill -0 "$CLAUDE_PID" 2>/dev/null; do
  if [ "$first" = 1 ] && [ -n "$WORKING" ]; then
    # Never clobber an already-registered focus with this short positional argument — only fill it
    # in when the row's working_on is still blank.
    mk session-touch NAME="$NAME" WORKING_IF_EMPTY="$WORKING"
  else
    mk session-touch NAME="$NAME"
  fi
  mk mission-build || true
  first=0
  slept=0
  while [ "$slept" -lt "$INTERVAL" ] && kill -0 "$CLAUDE_PID" 2>/dev/null; do
    sleep 60; slept=$((slept+60))
    # The holder enforces its own lease expiry (docs/swarm.md § Leases and holds): free this lane's expired
    # leases and log the RELEASE line it owes, with no model turn and no message to wait on.
    python3 "$KITDIR/context-db/bin/lease.py" expire --lane "$NAME" 2>&1 | sed 's/^/lease: /' || true
    sweep_tick || true
  done
done
echo "$(TZ="$TZ_DEFAULT" date +'%Y-%m-%d %I:%M %p %Z') owner $CLAUDE_PID gone — ending $NAME"
mk session-end NAME="$NAME"
mk mission-build || true
rm -f "$PIDFILE"
