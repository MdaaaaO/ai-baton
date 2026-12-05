#!/usr/bin/env bash
# preflight.sh <owner/repo> <pr> — one read of a PR's state before the runner spawns (SKILL.md step 0b).
# Prints ONE line for a person to read; it decides nothing and nothing unattended acts on it (pr-scan and
# trivial-check.py already filter the unattended paths). It writes nothing: no ledger row, no file, no GitHub write.
#   preflight: <repo>#<pr> state=<open|closed|merged> draft=<yes|no> requested=<direct|team|none> human_approvals=<n at head>
#     stale_approvals=<n> changes_requested=<n> flags=<none | a comma list of: merged closed draft own-pr already-reviewed
#     team-only not-requested human-approved human-approved-stale unknown>
# Flags: own-pr = the user wrote it; already-reviewed = the user has a submitted review and is not requested directly now
# (a direct re-request is a new review, no flag); team-only = requested only through a github.owner_teams team;
# not-requested = neither directly nor through such a team, and neither own-pr nor already-reviewed; human-approved = a human's
# latest review is APPROVED on the PR's current head; human-approved-stale = it is APPROVED on an older head;
# `unknown` is in `flags=` whenever any fact below could not be read.
# Two `gh api` reads: the pull, and its reviews (the pull does not carry them; one call cannot).
# Facts shared with other scripts (same reads; the differences are named):
#   requested  — trivial-check.py:287-290: login in requested_reviewers = direct, else a requested team slug in
#                github.owner_teams = team, else none (a review already submitted drops the login from the list)
#   humans     — a reviewer is human when the login is not in github.bots / the review bot, not the user, and does not end in
#                `[bot]` (trivial-check.py:337 lacks the `[bot]` rule). Each human's LATEST review stands, as in
#                pr-scan.sh:362 (an APPROVED, a CHANGES_REQUESTED, or a COMMENTED with a body; PENDING and a DISMISSED
#                review never stand). trivial-check.py:341-342 ignores COMMENTED, so approve-then-comment reads
#                approved there and not here.
# A fact that cannot be computed (a failed `gh` read, an empty or non-JSON body, a field missing or of the wrong type)
# prints `?` for it, one `unknown: <which>` line after the summary and `unknown` in flags=; never "flags=none".
# A hung `gh` is bounded to 60 s through `timeout` (or `gtimeout`) where one is installed; without either it is not bounded.
# Exit: 0 read complete (flags or none); 2 usage; 3 no GitHub login (kit_profile.py review-facts); 4 something unknown.
# Any other status (127 script not found, 1 a shell error) means no line was read: it is never "no flags".
set -uo pipefail
KIT="$(cd "$(dirname "$0")/../../.." && pwd)"
repo=${1:-}; pr=${2:-}
usage(){ echo "usage: preflight.sh <owner/repo> <pr>" >&2; exit 2; }
[ $# -eq 2 ] || usage
[[ $repo =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || usage
[[ ${repo%/*} =~ ^\.+$ || ${repo#*/} =~ ^\.+$ ]] && usage   # `..` is a path, not a name
[[ $pr =~ ^[1-9][0-9]*$ ]] || usage
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"  # github.sandbox_token_prefix, if any
FACTS=$(python3 "$KIT/context-db/bin/kit_profile.py" review-facts --need login) \
  || { echo "preflight.sh: no GitHub login (the kit_profile line above names where to set it)" >&2; exit 3; }
ME=$(jq -r .login <<<"$FACTS") && BOTS=$(jq -c '.bots // []' <<<"$FACTS") && TEAMS=$(jq -c '.owner_teams // []' <<<"$FACTS") \
  || { echo "preflight.sh: review-facts printed no JSON" >&2; exit 3; }
[ -n "$ME" ] && [ "$ME" != null ] || { echo "preflight.sh: no GitHub login" >&2; exit 3; }
T=(); if command -v timeout >/dev/null 2>&1; then T=(timeout 60); elif command -v gtimeout >/dev/null 2>&1; then T=(gtimeout 60); fi
unknown=()
pull=$(${T[@]+"${T[@]}"} gh api "repos/$repo/pulls/$pr" 2>/dev/null) || pull=""
jq -e 'type == "object"' <<<"$pull" >/dev/null 2>&1 || { pull='{}'; unknown+=("pull (gh api repos/$repo/pulls/$pr failed, was empty or not JSON)"); }
reviews=null
if raw=$(${T[@]+"${T[@]}"} gh api --paginate "repos/$repo/pulls/$pr/reviews?per_page=100" 2>/dev/null) && [ -n "$raw" ]; then
  # --paginate prints one array per page; a user is an object or null (a deleted account), a state a string
  reviews=$(jq -sc 'add' <<<"$raw" 2>/dev/null) || reviews=null
  jq -e 'type == "array" and all(.[]; type == "object" and (.state|type) == "string" and ((.user|type) == "object" or .user == null) and ((.commit_id // "")|type) == "string")' \
    <<<"$reviews" >/dev/null 2>&1 || reviews=null
fi
[ "$reviews" != null ] || unknown+=("reviews (gh api repos/$repo/pulls/$pr/reviews failed, was empty, not JSON or had an unexpected shape)")

state='?'; draft='?'; requested='?'; author=''; head=''
# a field absent or of the wrong type is unknown, never a default
if jq -e '(.state|type)=="string" and (.merged|type)=="boolean"' <<<"$pull" >/dev/null 2>&1; then
  state=$(jq -r 'if .merged then "merged" else .state end' <<<"$pull")
elif [ "$pull" != '{}' ]; then unknown+=("state (state or merged missing from the pull)"); fi
if jq -e '.draft|type=="boolean"' <<<"$pull" >/dev/null 2>&1; then draft=$(jq -r 'if .draft then "yes" else "no" end' <<<"$pull")
elif [ "$pull" != '{}' ]; then unknown+=("draft (missing from the pull)"); fi
if jq -e '(.user.login|type)=="string"' <<<"$pull" >/dev/null 2>&1; then author=$(jq -r '.user.login' <<<"$pull")
elif [ "$pull" != '{}' ]; then unknown+=("author (user.login missing from the pull)"); fi
if jq -e '(.head.sha|type)=="string" and (.head.sha|length)>0' <<<"$pull" >/dev/null 2>&1; then head=$(jq -r '.head.sha' <<<"$pull")
elif [ "$pull" != '{}' ]; then unknown+=("head (head.sha missing from the pull)"); fi
if jq -e '(.requested_reviewers|type)=="array" and (.requested_teams|type)=="array"' <<<"$pull" >/dev/null 2>&1; then
  requested=$(jq -r --arg me "$ME" --argjson teams "$TEAMS" \
    'if ([.requested_reviewers[].login] | index($me)) then "direct" elif ([.requested_teams[].slug] | any(. as $s | $teams | index($s))) then "team" else "none" end' <<<"$pull") \
    || { requested='?'; unknown+=("requested (requested_reviewers or requested_teams unreadable)"); }
elif [ "$pull" != '{}' ]; then unknown+=("requested (requested_reviewers or requested_teams missing from the pull)"); fi

appr='?'; stale='?'; chg='?'; mine=''
if [ "$reviews" != null ] && [ -n "$head" ]; then
  # one result per human: the latest review that stands; the counts are checked as integers before they are used
  counts=$(jq -r --argjson b "$BOTS" --arg me "$ME" --arg head "$head" '
    [.[] | select(.user != null and (.user.login|type) == "string" and .state != "PENDING")] as $all
    | ($all | map(select(.user.login == $me)) | length) as $mine
    | ([$all[] | select(.user.login as $u | $u != $me and ($b | index($u) | not) and (.user.login | endswith("[bot]") | not)
        and (.state == "APPROVED" or .state == "CHANGES_REQUESTED" or (.state == "COMMENTED" and ((.body // "") | length) > 0)))]
        | group_by(.user.login) | map(last)) as $last
    | "\([$last[] | select(.state == "APPROVED" and .commit_id == $head)] | length) \([$last[] | select(.state == "APPROVED" and .commit_id != $head)] | length) \([$last[] | select(.state == "CHANGES_REQUESTED")] | length) \($mine)"' <<<"$reviews" 2>/dev/null) || counts=""
  if [[ $counts =~ ^[0-9]+\ [0-9]+\ [0-9]+\ [0-9]+$ ]]; then read -r appr stale chg mine <<<"$counts"
  else unknown+=("reviews (could not be counted)"); fi
fi

flags=()
[ "$state" = merged ] && flags+=(merged)
[ "$state" = closed ] && flags+=(closed)
[ "$draft" = yes ] && flags+=(draft)
own=0; [ -n "$author" ] && [ "$author" = "$ME" ] && own=1
[ "$own" = 1 ] && flags+=(own-pr)
if [ -n "$mine" ] && [ "$mine" -gt 0 ] && [ "$requested" != direct ] && [ "$own" = 0 ]; then flags+=(already-reviewed); fi
[ "$requested" = team ] && flags+=(team-only)
if [ "$requested" = none ] && [ "$own" = 0 ] && [ "$mine" = 0 ] && [ -n "$author" ]; then flags+=(not-requested); fi
[ "$appr" != '?' ] && [ "$appr" -gt 0 ] && flags+=(human-approved)
[ "$stale" != '?' ] && [ "$stale" -gt 0 ] && flags+=(human-approved-stale)
[ ${#unknown[@]} -gt 0 ] && flags+=(unknown)
fl=none; [ ${#flags[@]} -gt 0 ] && fl=$(IFS=,; echo "${flags[*]}")
echo "preflight: $repo#$pr state=$state draft=$draft requested=$requested human_approvals=$appr stale_approvals=$stale changes_requested=$chg flags=$fl"
[ ${#unknown[@]} -eq 0 ] && exit 0
for u in "${unknown[@]}"; do echo "unknown: $u"; done
exit 4
