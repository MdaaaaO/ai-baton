#!/bin/sh
# hooks/log-fail.sh <command> [args...] - runs one Claude Code hook command from hooks/hooks.json and keeps a trace
# of its failure. Not a git hook: git runs only the hook names it knows (pre-push, commit-msg) from this directory.
#
# stdin and stdout pass straight through (the hook payload in, the hook's JSON decision out). stderr is held: a run
# that exits 0 drops it, as `2>/dev/null` did before; a run that exits non-zero appends ONE line to the session's
# hooks.log - UTC time, the command's name (the script and two arguments, 80 characters at most), its exit code and one stderr line cut to 200 characters (the first line,
# or the last when the first opens a Python traceback). Never the payload: it holds the user's prompt and files.
# The log is the one the first SessionStart command keeps (`kit_profile.py scratch`): a symlinked log is refused, a
# log of 1 MiB or more takes no more lines, and no scratch dir means no line - never a write anywhere else.
# The exit code is always 0: the decision travels as JSON on stdout, never as an exit code, so a crash never blocks
# (on Stop, PreToolUse and UserPromptSubmit an exit 2 would) and never shows as a hook error in the session.
set -f
[ "$#" -gt 0 ] || exit 0
{ err=$("$@" 2>&1 1>&3 3>&-); rc=$?; } 3>&1
[ "$rc" -eq 0 ] && exit 0
if [ "${1##*/}" = python3 ]; then name="${2##*/} ${3-} ${4-}"; else name="${1##*/} ${2-} ${3-}"; fi
name=$(printf '%s' "$name" | tr '[:cntrl:]' ' ' | cut -c1-80)
# shellcheck disable=SC2086 # split on purpose: it trims the blanks of the missing arguments (set -f: no globs)
set -- $name
here="${0%/*}"
S="$(python3 "$here/../context-db/bin/kit_profile.py" scratch 2>/dev/null)" || exit 0
T="$S/hooks.log"
{ [ -n "$S" ] && [ ! -L "$T" ] && ( : >>"$T" ) 2>/dev/null; } || exit 0
size=$(wc -c <"$T" | tr -d " ")
[ "${size:-0}" -lt 1048576 ] 2>/dev/null || exit 0
line=$(printf '%s\n' "$err" | awk 'NF { if (!f) f = $0; l = $0 }
  END { s = (f ~ /^Traceback /) ? l : f; gsub(/[[:cntrl:]]/, " ", s); print substr(s, 1, 200) }')
printf '%s hook %s exit %s: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" "$rc" "$line" >>"$T" 2>/dev/null
exit 0
