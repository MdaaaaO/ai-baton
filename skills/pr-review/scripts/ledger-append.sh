#!/usr/bin/env bash
# ledger-append.sh <ledger-path> [--lock <lock-path>]
# Appends one or more rows to the shared `.context/state/pr-review/ledger.jsonl` under a lock — the
# single writer every caller shares, so a model walked through "append a ledger row" (`reference/auto-approve.md`,
# the unattended path of `reference/runner.md`) or a script that marks rows (`pr-scan.sh --mark-only --run <dir>`) never
# hand-rolls its own `flock`/`jq` append again. `submit-review.sh` and `reply-threads.sh` still append
# their own ledger rows inline (their own `flock`/`jq`, not this script) — not callers of this one.
# `/pr-review --self` ends its run with one `self_reviewed` row (repo, pr, head, fixed, skipped) through this script.
#
# Rows come from stdin: one or more lines, each a single-line, compact JSON object (JSONL) — exactly the
# shape every row in the ledger already has (`{"repo","pr","head","status","ts",...}`; this script
# checks only the three keys a reader places a row by (`repo`, `pr`, `head`), the two optional counts `traps_hit` and `kb_added` when a row has them, and that each line is one JSON object, not the
# shape of a status, so it stays usable for whatever shape a future status needs). Blank trailing lines are ignored; a genuinely empty stdin (no rows to
# append) is a no-op, exit 0 — a caller with nothing new to mark should not need to skip calling this.
#
# Locking: `--lock <path>` (default: `.ledger.lock` next to <ledger-path>, the name every caller already
# uses) via `with_lock` (skills/_lib/portable.sh — flock where the host has it, the portable mkdir-based
# lock dir otherwise). `with_lock` itself is non-blocking; this script polls it five times a second for
# at least LEDGER_APPEND_TIMEOUT seconds (default 10, whole seconds only) so a writer racing another one
# retries instead of failing on the first busy tick — the lock is typically held only for the length of one
# append, and a burst of writers that started together must not all poll on the same whole-second tick
# (#695: once a second, the lock-dir backend let one writer through per tick, and 20 writers starved past
# the timeout on a slow host). All validated rows are written in ONE `>>` under the held lock, so a concurrent appender can
# never interleave into the middle of this call's rows.
#
# Exit codes (distinct, never a bare non-zero — a caller branches on these):
#   0  appended (or nothing on stdin to append)
#   1  bad input; NOTHING is written (all rows in the same call succeed or none do), the first bad line's number and content
#      (truncated) on stderr. A line is bad when it is not exactly one JSON object (two on a line, `7 {...}`), starts with a BOM,
#      holds bytes that are not UTF-8 or a `nan`/`Infinity` number, or is an object without a non-empty `repo`, a numeric `pr`
#      and a non-empty `head`, or whose optional `traps_hit` or `kb_added` is present and not a whole number of 0 or more
#      (#788: post.sh appends one `kb_flush` row per review with both counts, after the KB write; every reader keys off the
#      statuses it knows, so that row is read as no decision on its head and a row without the counts reads as before)
#   2  usage error: missing <ledger-path>, unknown flag, or --lock with no value
#   3  could not acquire the lock within LEDGER_APPEND_TIMEOUT — a live writer held it throughout;
#      safe to retry the whole call, nothing was written
#   4  could not write <ledger-path> (its parent directory is missing, or the `>>` itself failed —
#      permissions, disk full), or the directory of the lock is missing or not writable, or the lock file exists and is not writable: all are
#      checked before the first lock attempt, one stderr line names the directory, no wait; nothing was
#      written (a failed `>>` after the lock was taken releases it)
set -uo pipefail
KIT=$(cd "$(dirname "$0")/../../.." && pwd)
# shellcheck source=../../_lib/portable.sh
. "$KIT/skills/_lib/portable.sh"  # with_lock — GNU/Linux and macOS/BSD alike

usage() { echo "usage: ledger-append.sh <ledger-path> [--lock <lock-path>]  (rows as JSONL on stdin)" >&2; exit 2; }

[ $# -ge 1 ] || usage
LEDGER=$1; shift
LOCK="$(dirname "$LEDGER")/.ledger.lock"
while [ $# -gt 0 ]; do case $1 in
  --lock) [ $# -ge 2 ] || usage; LOCK=$2; shift 2;;
  *) usage;;
esac; done
[ -n "$LEDGER" ] || usage

# read stdin once, drop blank lines (a trailing newline from `printf '%s\n'` is not a row)
rows=$(cat); rows=$(printf '%s\n' "$rows" | LC_ALL=C sed '/^[[:space:]]*$/d')
[ -n "$rows" ] || exit 0   # nothing to append — not an error

# Validate and WRITE THE SAME THING: what is appended is jq's re-serialised object (`jq -c .`), never the raw
# line, so a reader (`jq -sc .` in pr-scan.sh, row-state.py) never meets a line this writer accepted and it
# cannot parse. Refused with exit 1, nothing written: a BOM, bytes that are not UTF-8, a `nan`/`Infinity`
# number, an array or scalar, two values on one line (`{"a":1} {"b":2}`, `7 {...}`, `{"a":1}{"b":2}`), an object without a
# non-empty `repo`, a numeric `pr` and a non-empty `head` (`{}` included).
bom=$(printf '\357\273\277')
n=0; out=""
while IFS= read -r line; do
  n=$((n+1))
  why=""
  case $line in "$bom"*) why="starts with a byte-order mark";; esac
  if [ -z "$why" ] && ! printf '%s' "$line" | iconv -f UTF-8 -t UTF-8 >/dev/null 2>&1; then why="is not valid UTF-8"; fi
  if [ -z "$why" ]; then
    # slurp: a line holding two values is no single row; a number jq reads as nan or infinite is no JSON
    canon=$(jq -c -s 'if length==1 and (.[0]|type=="object") and ([.[0]|..|numbers|select(isnan or isinfinite)]|length==0) then .[0] else error("no") end' 2>/dev/null <<<"$line") || why="is not a single JSON object"
  fi
  if [ -z "$why" ]; then
    # a row a reader cannot place (row-state.py fails the whole sweep on it) is refused here, at the writer
    jq -e '(.repo|type=="string" and length>0) and (.pr|type=="number") and (.head|type=="string" and length>0)' >/dev/null 2>&1 <<<"$canon" \
      || why="lacks a non-empty repo, a numeric pr or a non-empty head"
  fi
  if [ -z "$why" ]; then
    # the two review counts a `kb_flush` row carries (post.sh's flush): when present each is a whole number, 0 or more; an old
    # row without them is read as before (a reader takes a missing count as unknown, never as 0)
    jq -e '[.traps_hit, .kb_added] | all(.[]; . == null or (type == "number" and . >= 0 and . == floor))' >/dev/null 2>&1 <<<"$canon" \
      || why="has a traps_hit or kb_added that is not a whole number of 0 or more"
  fi
  if [ -n "$why" ]; then
    echo "ledger-append: stdin line $n $why: $(printf '%s' "$line" | head -c 160)" >&2
    exit 1
  fi
  out="$out$canon"$'\n'
done <<<"$rows"
rows=${out%$'\n'}

# A missing or unwritable directory is not a busy lock: `with_lock` cannot open its lock file there and
# would read as "held" for the whole timeout (exit 3, "safe to retry"). Say exit 4 at once instead.
# A path that already exists as a writable file needs no write access to its directory.
# Narrow race, accepted: a directory removed or chmod-ed after this check still ends as exit 3.
for target in "$LEDGER" "$LOCK"; do
  d=$(dirname "$target")
  if [ ! -d "$d" ]; then
    echo "ledger-append: directory $d does not exist (for $target)" >&2; exit 4
  fi
  if [ ! -w "$d" ] || [ ! -x "$d" ]; then
    if [ "$target" = "$LEDGER" ] || command -v flock >/dev/null 2>&1; then
      if [ -e "$target" ] && [ -w "$target" ] && [ -x "$d" ]; then continue; fi
    fi
    echo "ledger-append: directory $d is not writable (for $target)" >&2; exit 4
  fi
done
# a lock FILE that exists but cannot be opened for writing is no busy lock either (flock hosts)
if command -v flock >/dev/null 2>&1 && [ -e "$LOCK" ] && [ ! -w "$LOCK" ]; then
  echo "ledger-append: lock file $LOCK is not writable" >&2; exit 4
fi

timeout=${LEDGER_APPEND_TIMEOUT:-10}
acquired=""
polls=0
# Count the sleeps rather than subtracting `date +%s` stamps: those are whole seconds, so a start late
# in a wall-clock second made the wait end up to a second early (#520 — the macOS leg's mkdir-lock
# overhead tripped it about one run in three). Five 0.2 s polls per timeout second (BSD and GNU `sleep`
# both take a fraction), so the real wait is never shorter than the timeout, and a lock released
# mid-second is taken within the next 0.2 s instead of at the next whole second (#695).
while :; do
  if with_lock "$LOCK"; then acquired=1; break; fi
  [ "$polls" -ge $((timeout * 5)) ] && break
  sleep 0.2
  polls=$((polls + 1))
done
[ -n "$acquired" ] || { echo "ledger-append: could not acquire $LOCK within ${timeout}s — another writer held it" >&2; exit 3; }

werr=$(mktemp 2>/dev/null) || werr=""
if ! printf '%s\n' "$rows" >> "$LEDGER" 2>"${werr:-/dev/null}"; then
  echo "ledger-append: could not write $LEDGER: $([ -n "$werr" ] && cat "$werr")" >&2
  [ -n "$werr" ] && rm -f "$werr"
  exit 4
fi
[ -n "$werr" ] && rm -f "$werr"
exit 0
