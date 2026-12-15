#!/bin/bash
# pr-merge.sh <owner/repo> <pr> [<expected_head_sha>] — run the merge gates (bot review + approval + 0 open threads) and squash-merge when they hold.
#   phase 1: wait for the review bot's Assessment on the CURRENT head (review object, via bot-verdict.sh) — skipped
#     entirely when the repo's review bot is empty (github.review_bots, else github.review_bot; no-bot mode gates on CI + human review only; one line at start says which). In bot mode a head with no verdict and no pending bot request after 10 polls (a review takes minutes) is requested once (a pinned head allows it: no head moves).
#   phase 2: if BEHIND, update-branch (with expected_head_sha), force a full bot review on the merge head by
#     removing and re-adding the bot as a requested reviewer when in bot mode, wait again
#   phase 3: squash-merge once state is CLEAN, reviewDecision APPROVED, 0 unresolved threads
# With the optional expected head (a full sha or a prefix of at least 7 hex digits) the run is pinned to that head: it
#   refuses at start when the PR's head differs, stops (exit 1) on a BEHIND PR instead of running update-branch — a
#   moved head needs a new READY — and merges with `--match-head-commit <full sha>`. Without the pin nothing changes:
#   a BEHIND PR is updated (phase 2) and the squash-merge carries no head match.
# Every gh listing is paginated (per_page=100 + --paginate, reviewThreads cursor-looped): a PR with >30 reviews
# or >100 threads otherwise hides the newest verdict / an open thread and the wait never ends.
# Every gh/graphql call below checks its own exit status: a failed query is an ERROR line (to stdout — the
# Monitor reads stdout), never read as "no verdict yet" / "0 open threads".
# Exit 0 = the squash-merge call succeeded AND the PR's merged_at came back set (confirmed merged).
# Exit 1 = a gate failed, the merge call itself failed, or merged_at was still unset after a call that reported
#   success (verify by hand — never read exit 0 elsewhere as "merged", only this script's own exit 0).
# UNSTABLE + APPROVED: the required checks are read (`gh pr checks --required`); all green merges, naming the other
#   items that are not green; a failed required check exits 1; a pending one, a failed read or no required checks keep polling (never a merge).
# Exit 3 = gave up: CLEAN + APPROVED never held within the deadline (a bot verdict wait or the final poll loop).
set -u
R=$1; PR=$2; PIN=${3:-}; PINNED=0; [ $# -ge 3 ] && PINNED=1   # a present but empty third argument is a pin that failed to expand
KIT="$(cd "$(dirname "$0")/../.." && pwd)"
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"  # github.sandbox_token_prefix, if any
# Every non-zero exit (the many `exit 1`/`exit 3` paths) ends this run, and with it the PR's watch: say so once, from the
# EXIT trap, so the session re-arms pr-watch (or parks) instead of assuming the PR is still watched. To stdout, like
# err_line: the Monitor reads stdout only. It follows any ERROR/MERGE FAILED line of the same failure and adds what
# that line lacks (the watch is over), so the pair is deliberate, not a duplicate.
on_exit(){ local rc=$?; rm -f "$ERRF"; [ $rc -eq 0 ] || echo "pr-merge: watch ends (exit $rc) — re-arm pr-watch"; }
ERRF=$(mktemp); trap on_exit EXIT
err_line(){ echo "ERROR $R#$PR $(head -1 "$ERRF" 2>/dev/null | tr -d '\r')"; }
# The review bot's login comes from the env config, resolved for THIS repo (kit_profile.py review-bot: github.review_bots, else github.review_bot); PR_WATCH_BOT_LOGIN overrides (skips the
# lookup). `kit_profile.py get` exits 1 when the key is ABSENT (a real failure) and exits 0 printing an empty
# line when the value is merely "" — capture the exit status separately: a failed lookup is an error (this
# opens the merge gate the no-bot branch skips), never read the same as "no bot configured".
if [ -n "${PR_WATCH_BOT_LOGIN:-}" ]; then
  bot=$PR_WATCH_BOT_LOGIN
else
  bot=$(python3 "$KIT/context-db/bin/kit_profile.py" review-bot "$R" 2>"$ERRF"); botrc=$?
  [ $botrc -eq 0 ] || { [ -s "$ERRF" ] || echo "key absent from the env store — run kb.py config-set github.review_bot '' (or the bot login)" >"$ERRF"; err_line; exit 1; }
fi

head_of(){ gh pr view "$PR" --repo "$R" --json headRefOid -q '.headRefOid[0:9]' 2>"$ERRF"; }
head_full(){ gh pr view "$PR" --repo "$R" --json headRefOid -q '.headRefOid' 2>"$ERRF"; }   # update-branch needs the FULL sha, not the 9-char display prefix
merge_state(){ gh pr view "$PR" --repo "$R" --json mergeStateStatus -q .mergeStateStatus 2>"$ERRF"; }
verdict_on(){ PR_WATCH_BOT_LOGIN=$bot bash "$KIT/skills/pr-watch/bot-verdict.sh" "$R" "$PR" "$1" 2>"$ERRF"; }
# Remove then re-add the bot as a requested reviewer — a plain re-request is a no-op on a merge-commit head
# (GitHub thinks it already asked). This replaced flipping the PR to draft and back (`gh pr ready --undo` then
# `gh pr ready`): that toggle is visible to every other reviewer and cancels any `ready_for_review`-triggered
# run for the few seconds the PR sits in draft, for no benefit pr-merge.sh needs.
# Each call's own exit status is checked (never assumed): a refused re-request (a 422 where the bot login
# cannot be requested as a reviewer, or a 403) must be an ERROR line NOW, not a silent 40-minute wait_verdict
# timeout ending in exit 3 — and each call gets its OWN err_line before the next call's `2>"$ERRF"` overwrites it.
force_review(){
  gh api -X DELETE "repos/$R/pulls/$PR/requested_reviewers" -f "reviewers[]=$bot" >/dev/null 2>"$ERRF" || { err_line; return 1; }
  gh api -X POST "repos/$R/pulls/$PR/requested_reviewers" -f "reviewers[]=$bot" >/dev/null 2>"$ERRF" || { err_line; return 1; }
}
# The same two calls for phase 1, where a refusal is expected for some bots: no ERROR line, the message stays in $ERRF.
force_review_quiet(){
  gh api -X DELETE "repos/$R/pulls/$PR/requested_reviewers" -f "reviewers[]=$bot" >/dev/null 2>"$ERRF" || return 1
  gh api -X POST "repos/$R/pulls/$PR/requested_reviewers" -f "reviewers[]=$bot" >/dev/null 2>"$ERRF" || return 1
}
# reviewThreads, cursor-paginated (a PR with >100 threads otherwise hides an open one on page 2 forever).
open_threads(){
  local o=${R%/*} r=${R#*/} cursor="" total=0 resp rc
  local q1='query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){reviewThreads(first:100){pageInfo{hasNextPage endCursor}nodes{isResolved}}}}}'
  local q2='query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){pullRequest(number:$n){reviewThreads(first:100,after:$c){pageInfo{hasNextPage endCursor}nodes{isResolved}}}}}'
  while :; do
    if [ -n "$cursor" ]; then resp=$(gh api graphql -f query="$q2" -F o="$o" -F r="$r" -F n="$PR" -F c="$cursor" 2>"$ERRF")
    else resp=$(gh api graphql -f query="$q1" -F o="$o" -F r="$r" -F n="$PR" 2>"$ERRF"); fi
    rc=$?
    if [ $rc -ne 0 ] || [ -z "$resp" ]; then return 1; fi
    total=$((total + $(jq '[.data.repository.pullRequest.reviewThreads.nodes[] | select(.isResolved==false)] | length' <<<"$resp")))
    if [ "$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.hasNextPage' <<<"$resp")" = "true" ]; then
      cursor=$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.endCursor' <<<"$resp")
    else
      break
    fi
  done
  printf '%s\n' "$total"
}
# The review gate where the repo requires no review and reviewDecision is "": each reviewer's LATEST decisive review
# (APPROVED / CHANGES_REQUESTED / DISMISSED; comments do not decide) — any latest CHANGES_REQUESTED blocks, and an
# APPROVED counts only on the current head. Prints APPROVED | CHANGES_REQUESTED | NONE. All pages, merged before grouping.
review_gate_on_head(){
  local full out; full=$(head_full) && [ -n "$full" ] || return 1
  out=$(gh api --paginate "repos/$R/pulls/$PR/reviews?per_page=100" 2>"$ERRF") || return 1
  jq -rs --arg h "$full" '
    add // [] | map(select(.state == "APPROVED" or .state == "CHANGES_REQUESTED" or .state == "DISMISSED"))
    | group_by(.user.login) | map(max_by(.submitted_at))
    | if any(.state == "CHANGES_REQUESTED") then "CHANGES_REQUESTED"
      elif any(.state == "APPROVED" and .commit_id == $h) then "APPROVED"
      else "NONE" end' <<<"$out"
}
update_branch(){ gh api -X PUT "repos/$R/pulls/$PR/update-branch" -f expected_head_sha="$1" 2>"$ERRF" >/dev/null; }

# UNSTABLE means a check or status is not green; only the REQUIRED ones gate the merge. `gh pr checks` exits non-zero
# while any listed check is pending or failed, so the JSON on stdout decides (not the exit status). Returns 0 = required
# all green (merge), 1 = a required check still pending, 2 = a required check failed (needs a human), 3 = the read
# failed or `gh` has no `--json` here, 4 = no required checks are configured. For 1, 3 and 4 the caller polls on as
# before (waits for CLEAN, exit 3 at the deadline) and never merges on UNSTABLE; each note prints once per change.
UG_LAST=''   # script state, set here so nothing inherited from the caller's environment can mute the first line
ug_say(){ [ "$1" = "$UG_LAST" ] || { echo "$1"; UG_LAST=$1; }; }
unstable_gate(){
  local req all bad other
  req=$(gh pr checks "$PR" --repo "$R" --required --json name,bucket 2>"$ERRF")
  all=$(gh pr checks "$PR" --repo "$R" --json name,bucket 2>>"$ERRF")
  if grep -q "no required checks" "$ERRF" 2>/dev/null || jq -e 'type=="array" and length==0' <<<"$req" >/dev/null 2>&1; then
    ug_say "UNSTABLE on $H: no required checks are configured: waiting for CLEAN"; return 4
  fi
  if ! jq -e 'type=="array"' <<<"$req" >/dev/null 2>&1 || ! jq -e 'type=="array"' <<<"$all" >/dev/null 2>&1; then
    ug_say "required-checks read failed on $H (UNSTABLE) — not merging, waiting for CLEAN: $(head -1 "$ERRF" 2>/dev/null | tr -d '\r')"; return 3
  fi
  bad=$(jq -r '[.[] | select(.bucket=="fail" or .bucket=="cancel") | .name] | join(", ")' <<<"$req")
  [ -z "$bad" ] || { echo "UNSTABLE: required check failed on $H: $bad — not merging, needs a human"; return 2; }
  bad=$(jq -r '[.[] | select(.bucket!="pass" and .bucket!="skipping") | .name] | join(", ")' <<<"$req")
  [ -z "$bad" ] || { ug_say "UNSTABLE: required check not green yet on $H: $bad"; return 1; }
  other=$(jq -nr --argjson a "$all" --argjson r "$req" '($r | map(.name)) as $n | [$a[] | select((.name | IN($n[])) | not) | select(.bucket!="pass" and .bucket!="skipping") | "\(.name) (\(.bucket))"] | join(", ")')
  echo "UNSTABLE with every required check green on $H — merging; not green, not required: ${other:-none}"; return 0
}

# Phase 1 asks for the bot's review itself (`wait_verdict <head> ask`): a review takes several minutes and the Monitor
# window is 30, so for the first GRACE_POLLS polls (one a minute, inside the 40 tries) it only looks; a verdict on the
# head, or the bot in requested_reviewers, ends the question with no request. After them, with neither, it requests once.
# A refusal is an expected outcome for a bot that reviews by a workflow: one line, no ERROR, and the wait goes on.
GRACE_POLLS=10
wait_verdict(){
  local h=$1 ask=${2:-} v rc n pend msg asked=0
  for n in $(seq 1 40); do
    v=$(verdict_on "$h"); rc=$?
    case $rc in
      1) err_line; return 1 ;;
      2) return 1 ;;   # bot disappeared mid-run — defensive only, we only get here when $bot was non-empty at start
    esac
    if [ "$v" != none ]; then
      echo "BOT on $h: $v"
      [ "$v" = green ] && return 0 || return 1
    fi
    cur=$(head_of); [ -n "$cur" ] || { err_line; return 1; }
    [ "$cur" = "$h" ] || { echo "HEAD MOVED to $cur while waiting on $h — rerun"; return 2; }
    if [ "$ask" = ask ] && [ $asked -eq 0 ]; then
      pend=$(gh api --paginate "repos/$R/pulls/$PR/requested_reviewers" --jq '.users[].login' 2>"$ERRF") || { err_line; return 1; }
      if printf '%s\n' "$pend" | grep -qixF -- "$bot"; then asked=1
      elif [ "$n" -gt "$GRACE_POLLS" ]; then
        asked=1
        if force_review_quiet; then echo "phase 1: no bot request on $h — re-requested"
        else echo "phase 1: the request to $bot was refused ($(head -1 "$ERRF" | tr -d '\r')) — waiting for a review as before"; fi
      fi
    fi
    sleep 60
  done
  echo "TIMEOUT: no bot verdict on $h after 40 min"; return 3
}

[ "$PINNED" = 0 ] || [ -n "$PIN" ] || { echo "ERROR $R#$PR the expected head argument is empty (an unset variable?) — refusing rather than running unpinned; nothing was changed"; exit 1; }
H=$(head_of); [ -n "$H" ] || { err_line; exit 1; }
PINFULL=""
if [ -n "$PIN" ]; then
  # Checked before anything else touches the PR: no update-branch, no review re-request, no merge on another head.
  case "$PIN" in *[!0-9a-fA-F]*) echo "ERROR $R#$PR expected head '$PIN' is not a hex sha"; exit 1;; esac
  [ ${#PIN} -ge 7 ] && [ ${#PIN} -le 40 ] || { echo "ERROR $R#$PR expected head '$PIN' must be 7 to 40 hex digits"; exit 1; }
  PINFULL=$(head_full); [ -n "$PINFULL" ] || { err_line; exit 1; }
  pin_l=$(printf '%s' "$PIN" | tr 'A-F' 'a-f')
  case "$PINFULL" in "$pin_l"*) ;; *) echo "HEAD differs from the pinned $PIN: the PR is at $H — a moved head needs a new READY; nothing was changed"; exit 1;; esac
  echo "pr-merge: pinned to head $H — no update-branch, merge with --match-head-commit"
fi
if [ -n "$bot" ]; then echo "pr-merge: bot mode — gating on $bot Assessment + CI + human review"
else echo "pr-merge: no-bot mode (no review bot for this repo) — gating on CI + human review only"; fi
echo "pr-merge: watching $R#$PR until merge — no separate pr-watch needed"  # this run IS the PR's watch (session-register step 4)
echo "phase 1: head $H"
if [ -n "$bot" ]; then wait_verdict "$H" ask; wvrc=$?; [ $wvrc -eq 0 ] || { [ $wvrc -eq 3 ] && exit 3; exit 1; }; fi
ot=$(open_threads); [ $? -eq 0 ] || { err_line; exit 1; }
[ "$ot" = "0" ] || { echo "open threads after verdict — resolve them, then rerun"; exit 1; }
st=$(merge_state); [ -n "$st" ] || { err_line; exit 1; }
if [ "$st" = "BEHIND" ] && [ -n "$PIN" ]; then
  echo "BEHIND with the head pinned to $PIN — not updating the branch (that moves the head); a moved head needs a new READY"; exit 1
fi
if [ "$st" = "BEHIND" ]; then
  full=$(head_full); [ -n "$full" ] || { err_line; exit 1; }
  update_branch "$full"; [ $? -eq 0 ] || { err_line; exit 1; }
  sleep 30
  H=$(head_of); [ -n "$H" ] || { err_line; exit 1; }
  echo "phase 2: updated to $H"
  if [ -n "$bot" ]; then
    echo "forcing review"
    force_review || { echo "re-request to $bot failed — see ERROR line above"; exit 1; }
    wait_verdict "$H"; wvrc=$?; [ $wvrc -eq 0 ] || { [ $wvrc -eq 3 ] && exit 3; exit 1; }
  fi
  ot=$(open_threads); [ $? -eq 0 ] || { err_line; exit 1; }
  [ "$ot" = "0" ] || { echo "open threads on $H — resolve, then rerun"; exit 1; }
fi
for _ in $(seq 1 60); do
  resp=$(gh pr view "$PR" --repo "$R" --json headRefOid,mergeStateStatus,reviewDecision -q '[.headRefOid[0:9],.mergeStateStatus,.reviewDecision]|join("|")' 2>"$ERRF"); rc=$?
  if [ $rc -ne 0 ] || [ -z "$resp" ]; then err_line; exit 1; fi
  # split on `|`: reviewDecision is "" where the repo requires no review (#89) — a space split lost the field and
  # `set -u` killed the script before the merge
  IFS='|' read -r cur st rd <<EOF_RESP
$resp
EOF_RESP
  [ "$cur" = "$H" ] || { echo "HEAD MOVED to $cur — rerun"; exit 1; }
  if [ -z "$rd" ]; then  # no required review: the gate is still a review — each reviewer's latest, approved on this head
    rd=$(review_gate_on_head) && [ -n "$rd" ] || { err_line; exit 1; }
  fi
  if [ "$st $rd" = "UNSTABLE APPROVED" ]; then
    unstable_gate; ug=$?
    case $ug in 0) st=CLEAN;; 2) exit 1;; *) sleep 60; continue;; esac
  fi
  case "$st $rd" in
    "CLEAN APPROVED")
      # `gh pr merge`'s own exit status, not the exit status of the `tail` that used to trail it in a pipe —
      # that piped form reported "MERGE ATTEMPTED" (and exit 0) whether or not the merge actually went through.
      if [ -n "$PINFULL" ]; then merr=$(gh pr merge "$PR" --repo "$R" --squash --match-head-commit "$PINFULL" 2>&1); mrc=$?
      else merr=$(gh pr merge "$PR" --repo "$R" --squash 2>&1); mrc=$?; fi
      if [ $mrc -ne 0 ]; then echo "MERGE FAILED on $H: $(printf '%s' "$merr" | tail -1)"; exit 1; fi
      ma=$(gh api "repos/$R/pulls/$PR" --jq '.merged_at' 2>"$ERRF")
      if [ -n "$ma" ] && [ "$ma" != "null" ]; then echo "MERGED on $H"; exit 0
      else err_line; echo "gh pr merge reported success but merged_at is still unset on $H — verify by hand"; exit 1
      fi
      ;;
    "BLOCKED APPROVED"|"UNKNOWN APPROVED") sleep 60;;   # required checks still running (UNSTABLE is read above)
    "BEHIND APPROVED") echo "BEHIND again (main moved) — rerun"; exit 1;;
    *) echo "state '$st' decision '$rd' — needs a human (approval missing or checks red; NONE = no required review and no approval on this head)"; exit 1;;
  esac
done; echo "gave up: not CLEAN/APPROVED within the deadline"; exit 3
