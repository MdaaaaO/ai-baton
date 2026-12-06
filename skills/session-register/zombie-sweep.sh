#!/usr/bin/env bash
# zombie-sweep.sh [--kill]
#
# Lists — and with --kill, ends — this machine's zombie sessions: claude processes still running for sessions
# whose registry row already says `ended` (session-handoff ran, the pane was never closed — #655). Such a process
# pins its transcript's mtime, so a "move transcripts idle > N days" cleanup matches nothing and a dedicated
# transcript volume fills, while its heartbeat loop keeps touching a row nobody works on.
#
# The mapping comes from the heartbeat logs ($TMPDIR/ai-baton-<uid>/heartbeat-<key>.log, heartbeat.sh): each
# log's last `start name=<name> owner=<pid>` line names the session and its owning claude process. One process
# may own several logs (a handoff, then a new session registered in the same pane; an earlier key), so the
# verdict is per owner, judged across every log that names it — never per log. A log whose heartbeat loop is
# gone never vouches for a kill (no live loop at all reads STALE), yet an active row it names still keeps the
# owner LIVE — a loop can die under a working session — while a missing row from it proves nothing (a name
# renamed away, a log from before a reboot). One line per owner on stdout — <names> are every session name
# its logs carry, comma-joined, and row= their statuses in the same order (`none` for no row) — then a summary:
#   ZOMBIE <names> owner=<pid> comm=<comm> row=<ended|archived,…>  owner alive, a heartbeat loop alive, every
#                                                                  row ended or archived (a dead-loop log's
#                                                                  missing one aside)
#   LIVE <names> owner=<pid> row=<…>                               any row active (any status but ended), or
#                                                                  this session
#   UNREGISTERED <names> owner=<pid> row=<…>                       a live-loop name with no row in sessions/
#                                                                  or sessions/archive/, and none active
#   STALE <names> owner=<pid> …                                    every loop is gone: the logs may predate a
#                                                                  reboot and the pid belong to anyone
#   REUSED <names> owner=<pid> comm=<comm>                         the pid's comm is no longer claude-shaped
#   DEAD <names> owner=<pid>                                       owner gone (the loop ends the row itself)
#   UNMAPPED <log>                                                 no start line
#   RECENT <names> owner=<pid> row=<…> ended <m>m ago (under <N>m) a ZOMBIE whose youngest `ended` row ended under
#                                                                  --min-ended-minutes ago (its `ended_at:`): a
#                                                                  session may still be closing out its handoff
# Exit 3 when at least one ZOMBIE was listed (list mode), else 0.
# --kill sends SIGTERM to the ZOMBIE owners only — never to an unmapped, stale, reused, dead or unregistered pid
# (an unregistered pane may be the user's own terminal), never to an owner with any active row, and never to
# this script's own ancestry — printing KILLED / KILL FAILED per owner; exit 1 when a kill failed, else 0. The
# heartbeats then end the rows on their own (final stats written) within a minute. Before each SIGTERM it writes one
# notice to the owner's terminal (`ps -o tty=`; only when the owner is in that terminal's foreground group, written non-blocking): the session, when its row ended, SIGTERM / exit code 143, no work lost,
# the pane may be closed — and logs `NOTIFIED <names> owner=<pid>`, or `NOTICE SKIPPED <names> owner=<pid>` (no
# terminal, or the write failed) just before the KILLED line; a skipped notice never stops the kill. The notice names
# the caller: `--caller NAME` (or $ZOMBIE_SWEEP_CALLER) → "The sweep run by NAME"; none, run under heartbeat.sh → "The daily
# sweep"; none otherwise → "A sweep run by hand".
# Leases: list mode names what a sweep would free ("would free", no write); --kill frees them.
# Standby rows: the same split — list mode prints "would retire <name>" for a `standby` row past its `expires`
# (`swarm.standby_hours`), --kill retires it; each is followed by `owns: <tickets, PRs>`.
# --min-ended-minutes N (default 0, off) spares a ZOMBIE whose row ended under N minutes ago (RECENT); a row with no
# `ended_at:` reads as ended long ago. heartbeat.sh runs `--kill --min-ended-minutes 30` by itself about every
# `session.sweep_hours` (default 24), so a session closing out its handoff is never cut off; a manual run stays valid.
# CONTEXT_ROOT overrides the workspace's .context/ root; TMPDIR the log dir, exactly as for heartbeat.sh.
set -u
KITDIR=$(cd "$(dirname "$0")/../.." && pwd)
kill_mode=0; min_ended=0; caller=${ZOMBIE_SWEEP_CALLER:-}
usage() { echo "usage: zombie-sweep.sh [--kill] [--min-ended-minutes N] [--caller NAME]" >&2; exit 2; }
while [ $# -gt 0 ]; do
  case "$1" in
    --kill) kill_mode=1 ;;
    --min-ended-minutes) [ $# -ge 2 ] || usage; min_ended=$2; shift ;;
    --min-ended-minutes=*) min_ended=${1#*=} ;;
    --caller) [ $# -ge 2 ] || usage; caller=$2; shift ;;
    --caller=*) caller=${1#*=} ;;
    -h|--help) awk 'NR > 1 && /^set -u$/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"; exit 0 ;;
    *) usage ;;
  esac
  shift
done
case "$min_ended" in ''|*[!0-9]*) usage;; esac
case "$caller" in *[!A-Za-z0-9._-]*) usage;; esac
CTX=${CONTEXT_ROOT:-$(python3 "$KITDIR/context-db/bin/kit_profile.py" context 2>/dev/null)}
[ -n "$CTX" ] && [ -d "$CTX/sessions" ] || { echo "zombie-sweep: no sessions/ under '$CTX' (set CONTEXT_ROOT)" >&2; exit 2; }
BATON_TMP="${TMPDIR:-/tmp}/ai-baton-$(id -u 2>/dev/null || echo 0)"

# This script's own ancestry — never a kill target, whatever a log says.
anc=" "; p=$$
while [ -n "$p" ] && [ "$p" != 0 ] && [ "$p" != 1 ]; do
  anc="$anc$p "; p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' ')
done

# Who ran this sweep, for the notice: --caller NAME (or ZOMBIE_SWEEP_CALLER) wins; else `heartbeat` when a
# heartbeat.sh is in the ancestry (its scheduled tick, which passes no flag); else `manual`.
if [ -z "$caller" ]; then
  caller=manual
  for p in $anc; do
    case "$(ps -o args= -p "$p" 2>/dev/null)" in *heartbeat.sh*) caller=heartbeat; break;; esac
  done
fi

comm_of() { ps -o comm= -p "$1" 2>/dev/null | tr -d ' '; }   # empty = no such process; comm only, never argv

# row_status <name>: the row's `status:` (empty status reads `unknown`), `archived` for a row only under
# sessions/archive/ (plain, or gen_sessions' <name>-YYYYMMDD[-n] / <name>-undated[-n] shapes), '' for no row.
row_status() {
  local f="$CTX/sessions/$1.md" s g
  if [ -f "$f" ]; then
    s=$(sed -n '2,/^---$/{s/^status:[[:space:]]*//p;}' "$f" | head -n 1 | tr -d '"'"'"' ')
    echo "${s:-unknown}"; return
  fi
  for g in "$CTX/sessions/archive/$1.md" "$CTX/sessions/archive/$1"-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].md \
           "$CTX/sessions/archive/$1"-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9]*.md \
           "$CTX/sessions/archive/$1"-undated.md "$CTX/sessions/archive/$1"-undated-[0-9]*.md; do
    [ -f "$g" ] && { echo archived; return; }
  done
  echo ""
}

# ended_minutes <name>: whole minutes since the live row's `ended_at:` (session-end writes it), '' when the row has
# none (ended before the field existed, or archived) or it does not parse — such a row reads as ended long ago.
ended_minutes() {
  local v
  v=$(sed -n '2,/^---$/{s/^ended_at:[[:space:]]*//p;}' "$CTX/sessions/$1.md" 2>/dev/null | head -n 1 | tr -d '"'"'"' ')
  [ -n "$v" ] || return 0
  python3 -c 'import sys, datetime as d
try:
    t = d.datetime.strptime(sys.argv[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=d.timezone.utc)
except ValueError:
    sys.exit(0)
print(max(0, int((d.datetime.now(d.timezone.utc) - t).total_seconds() // 60)))' "$v" 2>/dev/null
}

# ended_hm <name>: the HH:MM of the live row's `ended_at:` (UTC), '' when it has none or it does not parse.
ended_hm() {
  local v
  v=$(sed -n '2,/^---$/{s/^ended_at:[[:space:]]*//p;}' "$CTX/sessions/$1.md" 2>/dev/null | head -n 1 | tr -d '"'"'"' ')
  case "$v" in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z) v=${v#*T}; echo "${v%:*}";; esac
}

# notify_owner <owner> <names>: one notice on the owner's controlling terminal; 0 when written, 1 when there is no
# terminal (`?`, `??`, `-`, empty), the owner is not in that terminal's foreground process group (another process
# owns the pane), the device is not writable, or the write would block or failed. The write is opened O_NONBLOCK and
# O_NOCTTY by python3 (no `timeout` binary needed), so a stopped or hung terminal skips the notice at once and the
# sweep never waits on it. Never fatal to a caller.
notify_owner() {
  local owner=$1 nms=$2 tty dev nm hm="" rest=$2 when msg grp tpg pg word=session who
  tty=$(ps -o tty= -p "$owner" 2>/dev/null | tr -d ' ')
  case "$tty" in ''|'?'|'??'|'-') return 1;; /*) dev=$tty;; *) dev=/dev/$tty;; esac
  [ -w "$dev" ] || return 1
  grp=$(ps -o tpgid=,pgid= -p "$owner" 2>/dev/null | tr -s ' ' | sed 's/^ //;s/ $//')
  tpg=${grp% *}; pg=${grp#* }
  case "$tpg" in ''|*[!0-9]*) return 1;; esac
  [ "$tpg" = "$pg" ] || return 1
  while [ -n "$rest" ] && [ -z "$hm" ]; do
    nm=${rest%%,*}
    if [ "$nm" = "$rest" ]; then rest=""; else rest=${rest#*,}; fi
    hm=$(ended_hm "$nm")
  done
  nms=$(printf %s "$nms" | tr -cd '[:alnum:]._,-')   # a name is data: no control bytes reach the terminal
  case "$nms" in *,*) word=sessions;; esac
  if [ -n "$hm" ]; then when="did its handoff at ${hm}Z"; else when="did its handoff"; fi
  case "$caller" in
    heartbeat) who="The daily sweep";;
    manual) who="A sweep run by hand";;
    *) who="The sweep run by $caller";;
  esac
  msg=$(printf 'ai-baton: %s %s %s.\n%s ends this process now (SIGTERM, exit code 143).\nNo work is lost. You can close this pane.\n' "$word" "$nms" "$when" "$who")
  python3 -c 'import os, sys
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
data = (sys.argv[2] + "\n").encode()
sys.exit(0 if os.write(fd, data) == len(data) else 1)' "$dev" "$msg" 2>/dev/null
}

# Pass 1 — every mapped log, in glob order: its owner, its name, whether its heartbeat loop still runs.
owners=(); names=(); fresh=(); unmapped=0
for log in "$BATON_TMP"/heartbeat-*.log; do
  [ -f "$log" ] || continue
  last=$(grep -F ' start name=' "$log" 2>/dev/null | tail -n 1)
  name=""; owner=""
  case "$last" in *" start name="*" owner="*)
    name=${last##* start name=}; name=${name%% *}
    owner=${last##* owner=}; owner=${owner%% *};;
  esac
  case "$owner" in ''|*[!0-9]*) unmapped=$((unmapped+1)); echo "UNMAPPED ${log##*/}"; continue;; esac
  loop=$(cat "${log%.log}.pid" 2>/dev/null)
  case "$loop" in ''|*[!0-9]*) loop="";; esac
  f=0; [ -n "$loop" ] && [ -n "$(comm_of "$loop")" ] && f=1
  owners+=("$owner"); names+=("$name"); fresh+=("$f")
done

# Pass 2 — one verdict per owner, first-seen order, over every log that names it.
zombies=0; live=0; unreg=0; stale=0; reused=0; dead=0; recent=0; failed=0; seen=" "
total=${#owners[@]}
for ((i = 0; i < total; i++)); do
  owner=${owners[$i]}
  case "$seen" in *" $owner "*) continue;; esac
  seen="$seen$owner "
  fnames=""; anames=""   # the names its live-loop logs carry; every name it was ever mapped to (deduped)
  for ((j = i; j < total; j++)); do
    [ "${owners[$j]}" = "$owner" ] || continue
    nm=${names[$j]}
    case ",$anames," in *",$nm,"*) ;; *) anames="$anames${anames:+,}$nm";; esac
    [ "${fresh[$j]}" = 1 ] || continue
    case ",$fnames," in *",$nm,"*) ;; *) fnames="$fnames${fnames:+,}$nm";; esac
  done
  comm=$(comm_of "$owner")
  [ -n "$comm" ] || { dead=$((dead+1)); echo "DEAD $anames owner=$owner"; continue; }
  [ -n "$fnames" ] || { stale=$((stale+1)); echo "STALE $anames owner=$owner (heartbeat loop gone — the log may predate a reboot)"; continue; }
  case "$comm" in claude|node|[0-9]*.[0-9]*.[0-9]*) ;; *) reused=$((reused+1)); echo "REUSED $anames owner=$owner comm=$comm"; continue;; esac
  case "$anc" in *" $owner "*) live=$((live+1)); echo "LIVE $anames owner=$owner (this session)"; continue;; esac
  # the rows behind every name: one active row keeps the owner LIVE — a dead-loop log's too, a loop can die
  # under a working session — else one live-loop name with no row UNREGISTERED (a dead-loop log's missing row
  # proves nothing: a name renamed away, a log from before a reboot), else every row ended or archived — a ZOMBIE
  rows=""; active=0; missing=0; young=""; rest=$anames
  while [ -n "$rest" ]; do
    nm=${rest%%,*}
    if [ "$nm" = "$rest" ]; then rest=""; else rest=${rest#*,}; fi
    st=$(row_status "$nm")
    case "$st" in
      ended)
        if [ "$min_ended" -gt 0 ]; then
          m=$(ended_minutes "$nm")
          [ -n "$m" ] && [ "$m" -lt "$min_ended" ] && { [ -z "$young" ] || [ "$m" -lt "$young" ]; } && young=$m
        fi;;
      archived) ;;
      '') st=none; case ",$fnames," in *",$nm,"*) missing=1;; esac;;
      *) active=1;;
    esac
    rows="$rows${rows:+,}$st"
  done
  if [ "$active" = 1 ]; then live=$((live+1)); echo "LIVE $anames owner=$owner row=$rows"; continue; fi
  if [ "$missing" = 1 ]; then unreg=$((unreg+1)); echo "UNREGISTERED $anames owner=$owner row=$rows"; continue; fi
  if [ -n "$young" ]; then
    recent=$((recent+1)); echo "RECENT $anames owner=$owner row=$rows ended ${young}m ago (under ${min_ended}m)"; continue
  fi
  zombies=$((zombies+1))
  if [ "$kill_mode" = 1 ]; then
    if notify_owner "$owner" "$anames"; then echo "NOTIFIED $anames owner=$owner"
    else echo "NOTICE SKIPPED $anames owner=$owner"; fi
    if kill -TERM "$owner" 2>/dev/null; then echo "KILLED $anames owner=$owner comm=$comm row=$rows"
    else failed=$((failed+1)); echo "KILL FAILED $anames owner=$owner comm=$comm row=$rows"; fi
  else
    echo "ZOMBIE $anames owner=$owner comm=$comm row=$rows"
  fi
done
# Leases a dead or expired holder left behind: list mode only names what a sweep would free (lease.py sweep
# --dry-run), so a read never writes; --kill frees them (lease.py sweep, one line each).
lease_rc=0
if [ "$kill_mode" = 1 ]; then python3 "$KITDIR/context-db/bin/lease.py" sweep 2>/dev/null || lease_rc=$?
else python3 "$KITDIR/context-db/bin/lease.py" sweep --dry-run 2>/dev/null || lease_rc=$?; fi
[ "$lease_rc" = 0 ] || echo "lease sweep did not run (exit $lease_rc)"
# Standby rows past `swarm.standby_hours`: list mode names them ("would retire", no write); --kill retires them, and
# either way one `owns:` line per row says which tickets and PRs it still holds.
retire_rc=0
if [ "$kill_mode" = 1 ]; then python3 "$KITDIR/context-db/bin/session.py" retire 2>/dev/null || retire_rc=$?
else python3 "$KITDIR/context-db/bin/session.py" retire --dry-run 2>/dev/null || retire_rc=$?; fi
[ "$retire_rc" = 0 ] || echo "standby retire did not run (exit $retire_rc)"
# Review bundles (pr-review/ scratch) of sessions that ended without a handoff: --kill removes those of a gone
# `pid-<n>` owner, and those with no live registry row (in the store the dir recorded) and no file modified for 24 h
# (kit_profile.py scratch --sweep-orphan-pr-review); a live recorded pid, a live registry row or anything unreadable keeps its bundle. List mode skips it.
if [ "$kill_mode" = 1 ]; then
  bundle_rc=0; bundle_out=$(python3 "$KITDIR/context-db/bin/kit_profile.py" scratch --sweep-orphan-pr-review 2>/dev/null) || bundle_rc=$?
  [ "$bundle_rc" = 0 ] || echo "review bundle sweep did not run (exit $bundle_rc)"
  [ -z "$bundle_out" ] || printf '%s\n' "$bundle_out" | grep -v '^no orphan' || true
fi
echo "zombie-sweep: $zombies zombie(s), $live live, $unreg unregistered, $stale stale, $reused reused, $dead dead, $unmapped unmapped, $recent recent"
if [ "$kill_mode" = 1 ]; then [ "$failed" = 0 ] || exit 1; exit 0; fi
[ "$zombies" = 0 ] || exit 3
exit 0
