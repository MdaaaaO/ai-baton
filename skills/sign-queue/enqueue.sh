#!/bin/sh
# enqueue.sh — put a commit+push job on the workspace owner's sign queue (run by any Claude session).
#
#   enqueue.sh <topic> <abs-worktree> <branch> <abs-msg-file> --by <session> [--rebase] [--new-branch] [--files <path> [--files <path> ...] | --files "<paths>" | --all]
#
#   --rebase       fetch origin <branch> and rebase -S onto FETCH_HEAD before pushing (remote is ahead,
#                  e.g. after a GitHub "Update branch" click). Decided here when not given: the remote tip
#                  (`ls-remote`) not in HEAD's history (`merge-base --is-ancestor`) adds it — except with
#                  --onto or --force-with-lease, which rewrite history on purpose. A remote commit this branch
#                  once had (its reflog) and rewrote away (amend/fixup/reset after a push) is refused
#                  instead: pass --force-with-lease <tip>. Given, it is forced on.
#   --new-branch   first push of the branch (push -u). Decided here when not given: no `refs/heads/<branch>`
#                  on origin adds it (never with --force-with-lease). Given, it is forced on.
#                  A worktree with no `origin` remote, or whose remote is not reachable from here (no SSH
#                  identity, offline: a note, never a refusal), decides neither; one in the middle of a rebase
#                  (`rebase-merge` / `rebase-apply` in its git dir) is refused.
#   --files        stage this one path, relative to the worktree. Repeat the flag for more than one path:
#                  each occurrence is staged as exactly the path given (spaces and all) — never split —
#                  and quoted in the job script as a single argument. Given exactly once, the legacy
#                  space-separated string still works for existing callers: the whole value is staged as
#                  one path when it already exists in the worktree or is tracked as such; otherwise it is
#                  split on whitespace into several paths (the old behaviour). So a lone path containing a
#                  space is staged as one path either way (one --files, or repeated --files); a *list* of
#                  paths that happen to contain a space must use one --files per path.
#                  A path is taken literally — never a glob and never git pathspec magic: `a*.txt` names
#                  the file called `a*.txt`, not its siblings. An empty value is refused.
#   --all          stage with `git add -A` on purpose. Exclusive with --files. Neither flag given falls back
#                  to `git add -A` too, but prints a warning either way — `-A` should never be a silent default.
#   --by <name>    REQUIRED — your session name (as shown by ListAgents) so a failure can be routed back to
#                  you. No fallback to a workspace identity: pass --by, or export SIGN_QUEUE_BY, or the
#                  enqueue exits 2 with a usage message.
#   --onto <upstream-branch>:<old-base-sha>
#                  stacked branch: after the commit, fetch origin <upstream-branch> and
#                  `rebase -S --onto FETCH_HEAD <old-base-sha>`, so every commit after <old-base-sha>
#                  (the local placeholder that stood in for the upstream branch's unsigned tree) is
#                  replayed on the upstream's real remote tip and the placeholder itself is dropped.
#                  Enqueue the upstream branch's job first: the fetch fails if it was never pushed.
#   --force-with-lease <remote-sha>
#                  the branch was ALREADY pushed and its history is being rewritten (a second --onto
#                  re-stack, an interactive fixup): push with --force-with-lease=refs/heads/<branch>:<remote-sha>
#                  so the push only lands if the remote still points at the tip you inspected (a plain push
#                  after --onto is rejected as non-fast-forward).
#                  Exclusive with --new-branch. Verify <remote-sha> via `gh api repos/<o>/<r>/branches/<branch>`.
#   --ticket <KEY> --epic <KEY> --pr <n> --summary "<text>"
#                  overview metadata for the owner's `make sign` table (signq.py). All optional: ticket is derived
#                  from the branch/topic, epic from the .context/ epic doc that mentions the ticket, PR via
#                  `gh pr list --head`, summary = first line of the message file. Pass them when you know
#                  better (a new branch has no PR yet; a ticket outside any context doc has no epic).
#   --supersede    fold this fix into the newest PENDING job of the same topic (and, when --by is also given,
#                  the same --by) instead of adding a second job for it: that job is deleted and its name
#                  printed, then this enqueue proceeds as usual. Refuses (exit 2, nothing touched) when the
#                  candidate already has a drain log or a parked `.failed` — it was attempted, not just queued,
#                  and dropping it would lose that history. A round the owner has not drained yet stays one job.
#
# The job is a self-contained POSIX sh script under .context/state/sign-queue/ that `make sign` (signq.py)
# runs on the host. Before enqueuing, verify `git -C <wt> status --short` shows exactly what the commit should
# contain and that the message file exists. One job = one commit.
set -eu
# WORKSPACE_* from plugin userConfig, if set — a failed lookup stops here instead of queuing a job without an identity (#123)
idenv=$(python3 "$(dirname "$0")/../../context-db/bin/kit_profile.py" identity-env) \
  || { echo "enqueue.sh: kit_profile.py identity-env failed — fix it before queuing" >&2; exit 2; }
eval "$idenv"
# The job is shell code run on the host with the signing key: every value goes in through sq(), never raw (#123).
# sq VALUE — VALUE as one single-quoted sh word ('…' with each ' written as '\''). Values are single-line (no_nl).
sq() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
NL='
'
# need <flag> <args left>: a value flag given last, with nothing after it, is a usage error — not a
# "parameter not set" from `set -u`.
need() { [ "$2" -ge 2 ] || { echo "$1 needs a value" >&2; exit 2; }; }
# out: one line into the job script, as given. `echo` rewrites a backslash in some shells (dash), which
# would turn a path like a\tb into something else.
out() { printf '%s\n' "$1"; }
no_nl() { case "$2" in *"$NL"*) echo "enqueue.sh: $1 contains a newline — refused" >&2; exit 2;; esac; }
# the queue lives in the workspace (#7): `<.context>/state/sign-queue/`, never under the kit (a plugin update deletes it)
if [ -z "${SIGN_QUEUE_DIR:-}" ]; then
  ctx=$(python3 "$(dirname "$0")/../../context-db/bin/kit_profile.py" context)
  [ -d "$ctx" ] || { echo "enqueue.sh: no workspace .context/ found ($ctx) — run from the workspace, or set SIGN_QUEUE_DIR" >&2; exit 2; }
  SIGN_QUEUE_DIR="$ctx/state/sign-queue"
  SIGN_QUEUE_CONTEXT="$ctx"
fi
# exported once resolved: the `signq.py meta` call below, and any signq.py this shell goes on to run, must land
# on the exact same queue directory this enqueue just resolved — never let a later call re-derive its own.
export SIGN_QUEUE_DIR
[ -n "${SIGN_QUEUE_CONTEXT:-}" ] && export SIGN_QUEUE_CONTEXT
Q=$SIGN_QUEUE_DIR
topic=$1; wt=$2; br=$3; msg=$4; shift 4
rebase=0; newbr=0; files_list=""; files_count=0; explicit_files=""; all=0; by="${SIGN_QUEUE_BY:-}"; onto=""; lease=""
ticket=""; epic=""; pr=""; summary=""; supersede=0; by_given=""
while [ $# -gt 0 ]; do
  case "$1" in
    --rebase) rebase=1;; --new-branch) newbr=1;;
    --files)
      need --files $#
      no_nl --files "$2"
      [ -n "$2" ] || { echo "--files needs a path" >&2; exit 2; }
      files_list="${files_list}${files_list:+$NL}$2"; files_count=$((files_count + 1)); explicit_files=1; shift;;
    --all) all=1;;
    --by) need --by $#; by=$2; by_given=1; shift;;
    --onto) need --onto $#; onto=$2; shift;;
    --force-with-lease) need --force-with-lease $#; lease=$2; shift;;
    --ticket) need --ticket $#; ticket=$2; shift;; --epic) need --epic $#; epic=$2; shift;;
    --pr) need --pr $#; pr=$2; shift;; --summary) need --summary $#; summary=$2; shift;;
    --supersede) supersede=1;;
    *) echo "unknown flag $1" >&2; exit 2;;
  esac; shift
done
if [ "$files_count" -gt 0 ] && [ $all = 1 ]; then echo "--files and --all are exclusive" >&2; exit 2; fi
# --by has no fallback (identity, not styling): a parked job with no owner can't be routed back to anyone.
if [ -z "$by" ]; then
  echo "usage: enqueue.sh <topic> <abs-worktree> <branch> <abs-msg-file> --by <session> [...] — --by is required (pass --by, or export SIGN_QUEUE_BY)" >&2
  exit 2
fi
no_nl worktree "$wt"; no_nl branch "$br"; no_nl "message path" "$msg"; no_nl --onto "$onto"; no_nl --by "$by"
[ -d "$wt/.git" ] || [ -f "$wt/.git" ] || { echo "no worktree at $wt" >&2; exit 2; }
[ -f "$msg" ] || { echo "no message file at $msg" >&2; exit 2; }
# a rebase stopped half-way (conflict, or started here without a signing key) is not a state to commit on:
# the job's `commit -S` would land in the middle of it. --git-path: a linked worktree keeps its own git dir.
for st in rebase-merge rebase-apply; do
  stp=$(git -C "$wt" rev-parse --git-path "$st") || { echo "enqueue.sh: git rev-parse failed in $wt" >&2; exit 2; }
  case "$stp" in /*) ;; *) stp="$wt/$stp";; esac
  if [ -e "$stp" ]; then
    echo "enqueue.sh: a rebase is in progress in $wt ($st) — \`git rebase --abort\` and enqueue again (the job rebases with -S when the remote moved), or finish it first" >&2
    exit 2
  fi
done
# commit style (WORKSPACE.md § Rules): Conventional Commits unless the repo overrides it — resolved by
# commit_style.py from the worktree's repo marker / commitlint / env config. SIGN_QUEUE_SKIP_STYLE=1 = deliberate one-off.
if [ "${SIGN_QUEUE_SKIP_STYLE:-0}" != "1" ]; then
  # commit_style.py check exit codes are not uniform: 1 = the message doesn't follow the repo's style
  # (fix the message), anything else = the tool itself failed (bad config, I/O, a crash) — fix the tool,
  # not the message. Treating both the same used to hide a broken commit_style.py behind a wrong hint.
  if python3 "$(cd "$(dirname "$0")/../.." && pwd)/context-db/bin/commit_style.py" check --quiet --dir "$wt" "$msg"; then
    :
  else
    style_rc=$?
    if [ "$style_rc" -eq 1 ]; then
      echo "message file $msg does not follow the repo's commit style — fix the message (or SIGN_QUEUE_SKIP_STYLE=1 for a deliberate one-off)" >&2
    else
      echo "enqueue.sh: commit_style.py check failed to run (exit $style_rc) — fix the tool or its config, not the message" >&2
    fi
    exit 2
  fi
fi
# The remote tip of <branch>, read once: it decides --new-branch / --rebase below and a clean worktree's
# push-only retry. origin/<branch> may not exist (single-branch clone) — ls-remote asks the remote itself.
# ls-remote piped straight into cut (the old shape) hides a real network/auth failure behind cut's own
# (near-always-zero) exit status: capture ls-remote's own output and exit code first, so a lookup that
# actually failed is never read as "branch doesn't exist yet" (empty output, exit 0, is the real "none").
# stderr goes to its own file: git and ssh also write there on success (a redirect warning, a new
# known-hosts line), and that text must never end up in the tip. Only the exact ref counts: the pattern
# `<branch>` also matches `refs/heads/<x>/<branch>`. A dirty worktree with no `origin` remote at all
# (nothing to ask) skips the lookup and decides nothing; a clean one still needs it for the retry check.
# A failed lookup on a dirty worktree never refuses the enqueue: an SSH remote refuses a process with no
# identity (the case this queue exists for), and an offline session is no different. It decides nothing
# (explicit flags still hold) and the drain, which can reach the remote, catches a non-fast-forward.
# Only the clean push-only retry stops on it: with no tip it cannot tell whether anything is left to push.
clean=0; [ -n "$(git -C "$wt" status --short)" ] || clean=1
# A detached worktree whose local refs/heads/<branch> is not HEAD: the job pushes HEAD by explicit refspec
# (#608), never the stale local ref; say so, since the local branch stays where it is.
if ! git -C "$wt" symbolic-ref -q HEAD >/dev/null; then
  local_ref=$(git -C "$wt" rev-parse -q --verify "refs/heads/$br" 2>/dev/null || true)
  if [ -n "$local_ref" ] && [ "$local_ref" != "$(git -C "$wt" rev-parse HEAD)" ]; then
    echo "note: detached HEAD; local refs/heads/$br is at $(printf '%.12s' "$local_ref"), not HEAD -> the job pushes HEAD:refs/heads/$br (the local branch is not moved)" >&2
  fi
fi
remote_tip=""; remote_read=0
if [ $clean = 1 ] || git -C "$wt" remote get-url origin >/dev/null 2>&1; then
  ls_remote_err=$(mktemp)
  if ls_remote_out=$(git -C "$wt" ls-remote --heads origin "$br" 2>"$ls_remote_err"); then
    rm -f "$ls_remote_err"
    remote_tip=$(printf '%s\n' "$ls_remote_out" | awk -v r="refs/heads/$br" '$2 == r { print $1; exit }')
    remote_read=1
  elif [ $clean = 1 ]; then
    echo "enqueue.sh: git ls-remote origin $br failed: $(cat "$ls_remote_err")" >&2
    rm -f "$ls_remote_err"
    exit 2
  else
    rm -f "$ls_remote_err"
    echo "note: remote not reachable here: --new-branch/--rebase not decided; pass them yourself if needed (a moved remote parks the job)" >&2
  fi
fi
if [ $clean = 1 ]; then
  # clean worktree: allow a push-only retry (commit already made on a previous drain, push failed)
  if [ -n "$remote_tip" ] && git -C "$wt" cat-file -e "$remote_tip^{commit}" 2>/dev/null; then
    ahead=$(git -C "$wt" rev-list --count "$remote_tip..HEAD" 2>/dev/null || echo 0)
  else
    ahead=$(git -C "$wt" rev-list --count "origin/$br..HEAD" 2>/dev/null || echo 0)
  fi
  [ "${ahead:-0}" -gt 0 ] || { echo "nothing to commit in $wt (and HEAD is not ahead of origin/$br)" >&2; exit 2; }
  echo "note: worktree clean, HEAD is $ahead commit(s) ahead of origin/$br -> push-only retry job" >&2
fi
case "$msg" in "$wt"/*)
  # the default `add -A` would commit the message file itself if it lives inside the worktree
  if [ "$files_count" -eq 0 ]; then echo "message file $msg is inside the worktree and no --files given: add -A would commit it. Put it under <workspace root>/.worktrees/ or pass --files" >&2; exit 2; fi;;
esac
case "$topic" in *[!A-Za-z0-9._-]*) echo "topic must be [A-Za-z0-9._-]" >&2; exit 2;; esac
if [ $supersede = 1 ]; then
  # every job's line 2 is `# sign-queue job: <topic>  (enqueued <date> by session <by>)` (fixed shape,
  # written below) — the newest PENDING job (job names sort chronologically: a UTC timestamp prefix)
  # whose topic (and, when --by was given, whose by) matches is the fold target.
  cand=""
  for f in "$Q"/*.sh; do
    [ -e "$f" ] || continue
    hdr=$(sed -n '2p' "$f" 2>/dev/null || true)
    case "$hdr" in "# sign-queue job: $topic  "*) ;; *) continue;; esac
    if [ -n "$by_given" ]; then
      case "$hdr" in *" by session $by)") ;; *) continue;; esac
    fi
    cand=$f  # "$Q"/*.sh globs in sorted order: the last match is the newest
  done
  if [ -n "$cand" ]; then
    cbase=$(basename "$cand")
    if [ -f "$Q/logs/$cbase.log" ] || [ -f "$Q/$cbase.failed" ]; then
      echo "enqueue.sh: --supersede refuses $cbase — it already has a drain log or a parked failure; resolve it by hand (make sign_show / sign_log / sign_retry) first" >&2
      exit 2
    fi
    # deletion itself is deferred to just before the new job is installed (below the --onto/--force-with-lease/
    # --files/signq.py meta checks): any of those can still `exit 2` and must leave the pending job untouched.
  fi
fi
if [ -n "$onto" ]; then
  case "$onto" in *:*) ;; *) echo "--onto expects <upstream-branch>:<old-base-sha>" >&2; exit 2;; esac
  onto_br=${onto%%:*}; onto_base=${onto#*:}
  git -C "$wt" cat-file -e "$onto_base^{commit}" 2>/dev/null || { echo "--onto: $onto_base is not a commit in $wt" >&2; exit 2; }
  [ $rebase = 0 ] || { echo "--onto and --rebase are exclusive (the --onto rebase already moves the branch)" >&2; exit 2; }
fi
if [ -n "$lease" ]; then
  case "$lease" in *[!0-9a-f]*|"") echo "--force-with-lease expects the remote tip sha" >&2; exit 2;; esac
  [ $newbr = 0 ] || { echo "--force-with-lease and --new-branch are exclusive" >&2; exit 2; }
fi
# --new-branch / --rebase decided from the remote, never left to the caller's guess (#50). Only ever turned
# on: a flag given explicitly stays on. --force-with-lease and --onto rewrite history on purpose, so the
# remote tip being "outside HEAD" is expected there and adds no rebase.
if [ $remote_read = 1 ]; then
  if [ -z "$remote_tip" ]; then
    if [ $newbr = 0 ] && [ -z "$lease" ]; then
      newbr=1; echo "note: origin has no branch $br yet -> --new-branch (push -u)" >&2
    fi
  elif [ $rebase = 0 ] && [ -z "$onto" ] && [ -z "$lease" ] \
       && ! git -C "$wt" merge-base --is-ancestor "$remote_tip" HEAD 2>/dev/null; then
    # Not in HEAD's history. Two causes, opposite answers. The remote moved on its own (someone pushed, an
    # "Update branch" click): this branch never had those commits, so rebasing onto them is right. This
    # worktree rewrote history (amend, fixup, reset after a push): a commit the remote still has was once on
    # this branch (its reflog) and is no longer in HEAD's history; a rebase would replay the rewrite on top
    # of the old commits and push it fast-forward, undoing it (a removed file comes back). That case is
    # refused: rewriting a pushed branch is a lease decision. Checked on the remote-only commits
    # (`rev-list <tip> --not HEAD`), so a rewrite is caught even when someone pushed on top of it since;
    # A tip not fetched here yet cannot be walked: only a rewrite buried under someone else's newer push
    # slips through then (a `git fetch` before enqueuing closes that gap). A missing or disabled reflog
    # (`core.logAllRefUpdates=false`, a fresh clone of the branch) leaves branch_log empty too: the reflog is the
    # only record of what this branch once pointed at, so the guard is off then and the rebase goes ahead.
    branch_log=$(git -C "$wt" reflog show --format=%H "refs/heads/$br" 2>/dev/null | sort -u)
    if [ -n "$branch_log" ] && git -C "$wt" cat-file -e "$remote_tip^{commit}" 2>/dev/null \
       && git -C "$wt" rev-list "$remote_tip" --not HEAD 2>/dev/null | grep -qxF -e "$branch_log"; then
      echo "enqueue.sh: origin/$br (at $(printf '%.12s' "$remote_tip")) still has commits this branch rewrote away (amend/fixup/reset after a push) — a plain push would be rejected and an auto --rebase would undo the rewrite. Pass --force-with-lease $remote_tip yourself if the rewrite is meant, or rebase onto the remote tip" >&2
      exit 2
    fi
    # never had here, or not even present (someone pushed after the last fetch): either way the push
    # would be rejected as non-fast-forward without a rebase onto the remote tip first
    rebase=1; echo "note: origin/$br is at $(printf '%.12s' "$remote_tip"), not in HEAD's history -> --rebase" >&2
  fi
fi
files=""
if [ "$files_count" -gt 0 ]; then
  # `git add -- <path>` fails ("pathspec did not match") on a deletion that is ALREADY staged (git rm):
  # such paths are in neither worktree nor index. They are already part of the commit, so drop them
  # from the add line; anything else that is neither present nor tracked is a typo -> refuse.
  kept=""
  # read once, with its own exit status: inside a pipe a failed git would read as "not a staged deletion"
  staged_del=$(git -C "$wt" diff --cached --name-only --diff-filter=D) \
    || { echo "enqueue.sh: git diff --cached failed in $wt — cannot tell which paths are staged deletions" >&2; exit 2; }
  # is_path: true when $1 already names a real path (worktree entry, tracked, or staged deletion) —
  # used below to decide, for a single legacy --files value, whether to keep it whole or split it.
  # --literal-pathspecs: `a*.txt` or `:(glob)x` is a file name here, never a pattern that matches others.
  is_path() {
    [ -e "$wt/$1" ] || git --literal-pathspecs -C "$wt" ls-files --error-unmatch -- "$1" >/dev/null 2>&1 \
      || printf '%s\n' "$staged_del" | grep -qxF -- "$1"
  }
  # check_one: $1 is one path, taken literally (never split further). sq(): a route dir with \$param
  # or a name with ' stays one literal path in the job script.
  check_one() {
    if [ -e "$wt/$1" ] || git --literal-pathspecs -C "$wt" ls-files --error-unmatch -- "$1" >/dev/null 2>&1; then kept="$kept $(sq "$1")"
    elif printf '%s\n' "$staged_del" | grep -qxF -- "$1"; then echo "note: $1 is an already-staged deletion, included via the index" >&2
    else echo "--files: $1 is neither in the worktree nor tracked" >&2; exit 2; fi
  }
  if [ "$files_count" -gt 1 ]; then
    # --files passed more than once: each occurrence is one literal path, never split on whitespace —
    # this is the only way to stage two paths where either one contains a space.
    oldIFS=$IFS
    set -f  # a path is taken as given, never a glob
    IFS=$NL
    for f in $files_list; do
      IFS=$oldIFS
      check_one "$f"
      IFS=$NL
    done
    IFS=$oldIFS
    set +f
  else
    # exactly one --files: the legacy space-separated-string shape. Keep it whole when it is already a
    # real path (so a single path with a space still works); otherwise split on whitespace, same as before.
    set -f  # a split word is a path, never a glob
    if is_path "$files_list"; then check_one "$files_list"
    else for f in $files_list; do check_one "$f"; done
    fi
    set +f
  fi
  files=$kept
fi
# one staging rule: explicit paths are the norm (--files); `git add -A` is the fallback, always flagged so it is
# never mistaken for a deliberate choice — the incident that motivated this (sign-queue reference/discipline.md)
# was exactly a `git add -A` sweeping in a leftover file nobody meant to commit.
if [ -z "$files" ]; then
  if [ $all = 1 ]; then echo "enqueue.sh: --all — staging $wt with \`git add -A\`" >&2
  else echo "enqueue.sh: no --files/--all given — staging $wt with \`git add -A\` (pass --files for explicit paths, or --all to make this intentional)" >&2
  fi
fi
# overview metadata (ticket / epic / repo / PR / subject) for `make sign`. Not best-effort: a bad --ticket/--epic/--pr
# is a mistake worth stopping on, so a failed `meta` call fails the enqueue instead of silently queuing a job
# signq.py can only partly describe.
flags=""
[ $rebase = 1 ] && flags="$flags,rebase"; [ $newbr = 1 ] && flags="$flags,new-branch"
[ -n "$onto" ] && flags="$flags,onto"; [ -n "$lease" ] && flags="$flags,force-with-lease"; [ -n "$files" ] && flags="$flags,files"
[ $all = 1 ] && flags="$flags,all"
nfiles=-1
[ -n "$files" ] && nfiles=$(python3 -I -c 'import shlex,sys; print(len(shlex.split(sys.argv[1])))' "$files")
meta=$(python3 "$(dirname "$0")/signq.py" meta "$wt" "$br" "$msg" --topic "$topic" --by "$by" --ticket "$ticket" \
         --epic "$epic" --pr "$pr" --summary "$summary" --flags "${flags#,}" --files "$nfiles") \
  || { echo "enqueue.sh: signq.py meta failed (see above) — fix the flag it rejected and re-run" >&2; exit 2; }
mkdir -p "$Q"  # the workspace queue dir is created on first use (#7) — nothing ships or seeds it
# The claim loop below writes `$claim` marker files with `2>/dev/null` (quiet on purpose: two enqueue.sh
# runs racing for the same name is normal). A queue dir that cannot be written for any OTHER reason (bad
# permissions, read-only mount, no space left) would otherwise exhaust all 1000 tries silently and get
# reported as "could not claim a unique job name" — the stop is right, that message names the wrong cause.
# Check once, up front, with the real error.
probe="$Q/.enqueue-write-probe.$$"
probe_err=$(mktemp)
if ! ( : > "$probe" ) 2>"$probe_err"; then
  echo "enqueue.sh: queue directory $Q is not writable: $(cat "$probe_err")" >&2
  rm -f "$probe_err"
  exit 2
fi
rm -f "$probe" "$probe_err"
# Unique, order-preserving job names: a second-resolution timestamp alone collides when two sessions (or
# one session, twice) enqueue in the same second — the older one's job file is silently overwritten. A
# zero-padded sequence number after the timestamp keeps the name lexically sortable (so `load_jobs`' plain
# glob-sort still drains in enqueue order) while making it unique. The sequence number is claimed with a
# `set -C` (noclobber) marker file — atomic across concurrent enqueue.sh processes, unlike "list the dir and
# pick the next free number" — and never globbed by signq.py (which only looks at `*.sh`/`*.sh.failed`).
ts=$(date -u +%Y%m%dT%H%M%SZ)
seq=0
while :; do
  seqf=$(printf '%03d' "$seq")
  try="$Q/${ts}-${seqf}-$topic.sh"
  claim="$try.claim"
  # both checks matter: the claim file alone only protects against a concurrent enqueue.sh racing for the
  # same name (the actual atomic point, via noclobber); an enqueue run after the claimant already exited
  # (and its EXIT trap already removed the claim) would otherwise reclaim the same sequence number and
  # silently overwrite the still-pending job file from the earlier run.
  if ( set -C; : > "$claim" ) 2>/dev/null; then
    # checked while holding the claim: nobody else can create this name now. A parked `.failed` twin counts
    # as taken too — `sign_retry` renames it back to this very name.
    if [ ! -e "$try" ] && [ ! -e "$try.failed" ]; then
      job=$try
      # EXIT alone is not enough: a shell killed by a signal skips it, so INT/TERM/HUP exit through it
      tmp=""
      trap 'rm -f "$claim" ${tmp:+"$tmp"}' EXIT
      trap 'exit 130' INT TERM HUP
      break
    fi
    rm -f "$claim"
  fi
  seq=$((seq + 1))
  [ "$seq" -lt 1000 ] || { echo "enqueue.sh: could not claim a unique job name under $Q for $ts-$topic" >&2; exit 2; }
done
tmp="$job.tmp.$$"
{
  echo '#!/bin/sh'
  out "# sign-queue job: $topic  (enqueued $(date -u +%FT%TZ) by session $by)"
  out "# worktree $wt  branch $br"
  [ -n "$meta" ] && out "# META $meta"
  echo 'set -eu'
  out "WT=$(sq "$wt")"; out "BR=$(sq "$br")"; out "MSG=$(sq "$msg")"
  # the listed paths are staged literally (see is_path above); nothing after the add line takes a pathspec
  if [ -n "$files" ]; then echo 'GIT_LITERAL_PATHSPECS=1; export GIT_LITERAL_PATHSPECS'; out "git -C \"\$WT\" add -- $files"; elif [ -n "$explicit_files" ]; then echo '# all listed files were already staged'; else echo 'git -C "$WT" add -A'; fi
  echo 'git -C "$WT" diff --cached --stat'
  echo '# commit only if something is staged (a retry after a failed push must not fail here)'
  echo 'if ! git -C "$WT" diff --cached --quiet; then git -C "$WT" commit -S -F "$MSG"; else echo "(already committed)"; fi'
  if [ $rebase = 1 ]; then
    echo 'git -C "$WT" fetch origin "$BR"'
    # FETCH_HEAD, not origin/$BR: a single-branch / partial clone (refspec = main only)
    # never creates refs/remotes/origin/<branch>, so origin/$BR is an "invalid upstream".
    # -f/--force-rebase: without it, a rebase whose upstream did not move since the branch was last
    # based on it is a no-op — git leaves every existing commit exactly as it is, ones made without a signing key
    # included, instead of replaying (and re-signing) them. -f always replays the range, so a commit
    # made unsigned by a session comes out signed on this, the host side of the queue.
    echo 'git -C "$WT" rebase -S -f FETCH_HEAD'
  fi
  if [ -n "$onto" ]; then
    out "UP=$(sq "$onto_br")"; out "OLD_BASE=$(sq "$onto_base")"
    echo '# stacked branch: replay our commits on the upstream branch'"'"'s pushed tip, dropping the local placeholder'
    echo 'git -C "$WT" fetch origin "$UP"'
    # -f: same trap as --rebase above — a re-stack whose upstream tip has not moved since the last
    # enqueue is otherwise a no-op and leaves commits made without a signing key unsigned.
    echo 'git -C "$WT" rebase -S -f --onto FETCH_HEAD "$OLD_BASE"'
  fi
  # Belt and braces on top of -f above: verify every commit about to be pushed, not just HEAD (a
  # signed HEAD says nothing about the commits beneath it). OLDTIP is the remote tip the push is
  # landing on: FETCH_HEAD when a rebase/re-stack just ran (it fetched the relevant remote tip),
  # else the inspected --force-with-lease sha. A plain push / --new-branch has no such known tip to
  # diff against here and is left to the existing per-commit `commit -S` guarantee.
  if [ -n "$onto" ] || [ $rebase = 1 ]; then
    echo 'OLDTIP=$(git -C "$WT" rev-parse FETCH_HEAD)'
  elif [ -n "$lease" ]; then
    echo "OLDTIP=$(sq "$lease")"
  fi
  if [ -n "$onto" ] || [ $rebase = 1 ] || [ -n "$lease" ]; then
    echo 'unsigned=""'
    # revs on its own line: a `for … in $(cmd)` list does not propagate cmd'"'"'s exit under `set -e` (the shell
    # only checks the exit of the whole pipeline/expansion at the point of the simple command it feeds), so a
    # bad OLDTIP (e.g. an unfetched --force-with-lease sha) would otherwise empty the loop instead of failing.
    # --not --remotes=origin: only the commits this push ADDS are checked. A commit some origin/* ref already
    # reaches — GitHub's own web-flow merge commit on the base branch a rebase just crossed, say — is not this
    # job's to sign or refuse: a host without gpg reads its GPG signature as N and parked the job UNSIGNED for a
    # commit it never made (#656). A lagging remote-tracking ref only widens the check, never narrows it.
    echo 'revs=$(git -C "$WT" log --format="%H:%G?" "$OLDTIP..HEAD" --not --remotes=origin)'
    echo 'for sc in $revs; do'
    echo '  sig=${sc##*:}'
    echo '  # N = no signature, B = bad one: never push those. G/U/E carry a signature (U = key not in the allowed'
    echo '  # signers, E = this host cannot verify it, e.g. no gpg.ssh.allowedSignersFile) — the drain reports which.'
    echo '  case "$sig" in N|B) unsigned="$unsigned ${sc%%:*}" ;; esac'
    echo 'done'
    echo '# never push a row the drain would have to report as unsigned: refuse and park the job instead'
    echo 'if [ -n "$unsigned" ]; then echo "UNSIGNED$unsigned"; exit 1; fi'
  fi
  # An explicit HEAD:refs/heads/<branch> refspec in every shape (#608): a bare "$BR" resolves to the LOCAL
  # refs/heads/<branch>, which in a worktree detached at origin/<branch> still points at the old tip — git
  # says "Everything up-to-date", exits 0, and the signed commit stays on the detached HEAD.
  if [ $newbr = 1 ]; then echo 'git -C "$WT" push -u origin "HEAD:refs/heads/$BR"'
  elif [ -n "$lease" ]; then echo "LEASE=$(sq "$lease")"; echo '# rewritten history of an already-pushed branch: land only if the remote tip is still the one we inspected'; echo 'git -C "$WT" push --force-with-lease="refs/heads/$BR:$LEASE" origin "HEAD:refs/heads/$BR"'
  else echo 'git -C "$WT" push origin "HEAD:refs/heads/$BR"'; fi
  # The push's exit status is not proof that it landed: ask the remote. A failed ls-remote leaves TIP empty,
  # which fails the check too. Only then print the "pushed" marker the drain records as success.
  echo 'HEAD_SHA=$(git -C "$WT" rev-parse HEAD)'
  echo 'TIP=$(git -C "$WT" ls-remote origin "refs/heads/$BR" | awk -v r="refs/heads/$BR" '"'"'$2 == r { print $1; exit }'"'"')'
  echo 'if [ "$TIP" != "$HEAD_SHA" ]; then [ -n "$TIP" ] || TIP="<none>"; echo "PUSH NOT LANDED: origin $BR is at $TIP, HEAD is $HEAD_SHA"; exit 1; fi'
  echo 'git -C "$WT" log --format="pushed %h %G? %s" -1'
} > "$tmp"
# --supersede's actual deletion: every check above (--onto, --force-with-lease, --files, signq.py meta) has
# now had its chance to `exit 2` — only past this point is the new job guaranteed to be installed, so only
# past this point is dropping the old one safe.
if [ -n "${cand:-}" ]; then
  rm -f "$cand"
  echo "enqueue.sh: --supersede dropped $cbase" >&2
fi
mv "$tmp" "$job"
# three outcomes, not two: a failed PR lookup (gh errored or timed out) must read differently from a clean
# "no PR yet" (new branch, nothing to find) and from "no gh on PATH" (lookup never ran) — mirrors
# signq.py's own Job.pr_label(), the table this same metadata feeds on the owner's `make sign`.
[ -n "$meta" ] && printf '%s' "$meta" | python3 -I -c '
import json,sys; m=json.load(sys.stdin)
if m.get("pr"):
    pr = "#%s" % m["pr"]
elif m.get("pr_lookup_error"):
    pr = "PR lookup failed (%s)" % m["pr_lookup_error"]
elif m.get("pr_lookup_skipped"):
    pr = "no gh -> pass --pr"
else:
    pr = "no PR yet"
print("queued %s: %s · epic %s · %s %s · %s" % (m.get("topic"), m.get("ticket") or "?", m.get("epic") or "?",
      (m.get("repo") or "?").split("/")[-1], pr, m.get("subject") or ""))' >&2
echo "$job"
