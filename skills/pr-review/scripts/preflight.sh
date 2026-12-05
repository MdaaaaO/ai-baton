#!/usr/bin/env bash
# preflight.sh <owner/repo> <pr> — one read of a PR's state before the runner spawns (SKILL.md step 0b).
# Prints ONE line for a person to read; it decides nothing and nothing unattended acts on it (pr-scan and
# trivial-check.py already filter the unattended paths). It writes nothing: no ledger row, no file, no GitHub write.
#   preflight: <repo>#<pr> state=<open|closed|merged> draft=<yes|no> requested=<direct|team|none>
#     human_approvals=<n> changes_requested=<n> flags=<none|unknown|merged,closed,draft,team-only,not-requested,human-approved>
# Two `gh api` reads: the pull, and its reviews (the pull does not carry them; one call cannot).
# The facts match skills/pr-review/scripts/trivial-check.py (the same reads, the same words):
#   requested  — login in requested_reviewers = direct (:287,290); else a requested team slug in github.owner_teams = team;
#                else none (a review already submitted drops the login from requested_reviewers: a re-review reads `none`)
#   humans     — reviews not by a bot (github.bots + review bot) or by the user; the last APPROVED / CHANGES_REQUESTED per
#                login stands (:337-344)
# A fact that cannot be computed (a failed or timed-out `gh` read, bad JSON, a field missing from the answer) prints
# `unknown: <which>` lines after the summary line (the fact itself reads `?`) and exits 4 — never "flags=none".
# Exit: 0 read complete (flags or not); 2 usage; 3 no GitHub login (kit_profile.py review-facts); 4 something unknown.
set -uo pipefail
KIT="$(cd "$(dirname "$0")/../../.." && pwd)"
repo=${1:-}; pr=${2:-}
if [ $# -ne 2 ] || ! [[ $repo =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || ! [[ $pr =~ ^[0-9]+$ ]]; then
  echo "usage: preflight.sh <owner/repo> <pr>" >&2; exit 2
fi
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"  # github.sandbox_token_prefix, if any
FACTS=$(python3 "$KIT/context-db/bin/kit_profile.py" review-facts --need login) \
  || { echo "preflight.sh: no GitHub login (the kit_profile line above names where to set it)" >&2; exit 3; }
ME=$(jq -r .login <<<"$FACTS"); BOTS=$(jq -c '.bots // []' <<<"$FACTS"); TEAMS=$(jq -c '.owner_teams // []' <<<"$FACTS")
T=(); command -v timeout >/dev/null 2>&1 && T=(timeout 60)
unknown=()
pull=$("${T[@]}" gh api "repos/$repo/pulls/$pr" 2>/dev/null) || pull=""
jq -e 'type == "object"' <<<"$pull" >/dev/null 2>&1 || { pull='{}'; unknown+=("pull (gh api repos/$repo/pulls/$pr failed or was not JSON)"); }
reviews=$("${T[@]}" gh api --paginate "repos/$repo/pulls/$pr/reviews?per_page=100" 2>/dev/null | jq -sc 'add // []' 2>/dev/null) || reviews=""
jq -e 'type == "array" and all(.[]; type == "object")' <<<"$reviews" >/dev/null 2>&1 || { reviews='null'; unknown+=("reviews (gh api repos/$repo/pulls/$pr/reviews failed or was not JSON)"); }

state='?'; draft='?'; requested='?'
# a field absent or of the wrong type is unknown, never a default
if jq -e '(.state|type)=="string" and (.merged|type)=="boolean"' <<<"$pull" >/dev/null 2>&1; then
  state=$(jq -r 'if .merged then "merged" else .state end' <<<"$pull")
elif [ "$pull" != '{}' ]; then unknown+=("state (state or merged missing from the pull)"); fi
if jq -e '.draft|type=="boolean"' <<<"$pull" >/dev/null 2>&1; then draft=$(jq -r 'if .draft then "yes" else "no" end' <<<"$pull")
elif [ "$pull" != '{}' ]; then unknown+=("draft (missing from the pull)"); fi
if jq -e '(.requested_reviewers|type)=="array" and (.requested_teams|type)=="array"' <<<"$pull" >/dev/null 2>&1; then
  requested=$(jq -r --arg me "$ME" --argjson teams "$TEAMS" \
    'if ([.requested_reviewers[].login] | index($me)) then "direct" elif ([.requested_teams[].slug] | any(. as $s | $teams | index($s))) then "team" else "none" end' <<<"$pull")
elif [ "$pull" != '{}' ]; then unknown+=("requested (requested_reviewers or requested_teams missing from the pull)"); fi
appr='?'; chg='?'
if [ "$reviews" != null ]; then
  read -r appr chg < <(jq -r --argjson b "$BOTS" --arg me "$ME" '
    [.[] | select((.user.login // "") as $u | $u != "" and ($b | index($u) | not) and $u != $me and (.state == "APPROVED" or .state == "CHANGES_REQUESTED"))]
    | group_by(.user.login) | map(last.state) | "\(map(select(. == "APPROVED")) | length) \(map(select(. == "CHANGES_REQUESTED")) | length)"' <<<"$reviews")
fi
flags=()
[ "$state" = merged ] && flags+=(merged)
[ "$state" = closed ] && flags+=(closed)
[ "$draft" = yes ] && flags+=(draft)
[ "$requested" = team ] && flags+=(team-only)
[ "$requested" = none ] && flags+=(not-requested)
[ "$appr" != '?' ] && [ "$appr" -gt 0 ] && flags+=(human-approved)
fl=none; [ ${#unknown[@]} -gt 0 ] && fl=unknown   # an unread fact is never "none"
[ ${#flags[@]} -gt 0 ] && fl=$(IFS=,; echo "${flags[*]}")
echo "preflight: $repo#$pr state=$state draft=$draft requested=$requested human_approvals=$appr changes_requested=$chg flags=$fl"
[ ${#unknown[@]} -eq 0 ] && exit 0
for u in "${unknown[@]}"; do echo "unknown: $u"; done
exit 4
