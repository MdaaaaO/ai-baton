#!/bin/sh
# hooks/log-fail.sh [--rc] [--keep-stderr] <command> [args...] - runs one Claude Code hook command from
# hooks/hooks.json or the root settings.json and keeps a trace of its failure. Not a git hook: git runs only the hook names it knows
# (pre-push, commit-msg) from this directory.
#
# stdin and stdout pass straight through (the hook payload in, the hook's JSON decision out). stderr is held: a run
# that exits 0 drops it, as `2>/dev/null` did before (`--keep-stderr`: appends it to the log as it is, for a command
# whose notes belong there); a run that exits non-zero appends ONE line to the session's hooks.log - UTC time, the
# command's name (the script and two arguments, 80 characters at most), its exit code and one stderr line cut to 200
# characters (the first line, or the last when the first opens a Python traceback). Never the payload, though an
# error line can name a path the payload gave (a transcript path); the log stays in the user's own scratch dir.
# The log is the one `kit_profile.py scratch` names: it is written only when it is a regular file or absent (a
# symlink, a FIFO or anything else is refused), a log of 1 MiB or more takes no more lines, and no scratch dir means
# no line - never a write anywhere else. A command the harness kills at its timeout takes this wrapper with it: no
# line.
# Exit: 0 always, so a crash never blocks (on Stop, PreToolUse and UserPromptSubmit an exit 2 would) and never shows
# as a hook error; the decision travels as JSON on stdout. `--rc`: the command's own exit code instead, for the
# first SessionStart command, which prints its own notice on a failure.
set -f
pass_rc=0 keep=0
while :; do
  case "${1-}" in
    --rc) pass_rc=1; shift ;;
    --keep-stderr) keep=1; shift ;;
    *) break ;;
  esac
done
[ "$#" -gt 0 ] || exit 0
{ err=$("$@" 2>&1 1>&3 3>&-); rc=$?; } 3>&1
out() { if [ "$pass_rc" = 1 ]; then exit "$rc"; fi; exit 0; }
if [ "$rc" -eq 0 ]; then { [ "$keep" = 1 ] && [ -n "$err" ]; } || out; fi
if [ "${1##*/}" = python3 ]; then name="${2##*/} ${3-} ${4-}"; else name="${1##*/} ${2-} ${3-}"; fi
name=$(printf '%s' "$name" | tr '[:cntrl:]' ' ' | cut -c1-80)
# shellcheck disable=SC2086 # split on purpose: it trims the blanks of the missing arguments (set -f: no globs)
set -- $name
here="${0%/*}"
S="$(python3 "$here/../context-db/bin/kit_profile.py" scratch 2>/dev/null)" || out
T="$S/hooks.log"
[ -n "$S" ] && [ ! -L "$T" ] && { [ ! -e "$T" ] || [ -f "$T" ]; } || out
( : >>"$T" ) 2>/dev/null || out
size=$(wc -c <"$T" | tr -d " ")
[ "${size:-0}" -lt 1048576 ] 2>/dev/null || out
if [ "$rc" -eq 0 ]; then
  printf '%s\n' "$err" >>"$T" 2>/dev/null
  out
fi
line=$(printf '%s\n' "$err" | awk 'NF { if (!f) f = $0; l = $0 }
  END { s = (f ~ /^Traceback /) ? l : f; gsub(/[[:cntrl:]]/, " ", s); print substr(s, 1, 200) }')
printf '%s hook %s exit %s: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" "$rc" "$line" >>"$T" 2>/dev/null
out
