#!/usr/bin/env bash
# reply-threads.sh preview|submit --repo O/R --pr N --head SHA --request FILE [--confirm DIGEST]
# request FILE: {"replies":[{"thread_id":"PRRT_…","body":"…","resolve":false,"again":false}]}
# exits:   0 done (or preview ok) · 1 at least one reply failed (status partial; the lock stays when any reply landed) · 2 request refused
#          (shape, lint, or a plan problem: thread not found/resolved, resolve refused, already replied) · 3 a gh read failed or the
#          head moved · 4 --confirm does not match the digest · 5 this exact batch was already submitted (the lock stays, so a retry
#          never posts a second copy; fix a partial batch with a NEW request holding only the threads still missing).
# already replied: a thread whose last comment is ours AND is a reply (the thread has more than one comment) or whose id sits in a
#          `replied` ledger row of this PR, or in which one of our last 10 comments has the same body (only the last 10 are read), is
#          refused (exit 2) unless its request item has "again": true. A thread of one comment of ours, never answered by us, is open. The digest covers the request only (repo, pr, head, thread_id, body,
#          resolve, again), never live thread state, so a reply that landed does not change it.
# Replies inside existing review threads (GraphQL). `resolve:true` is honoured ONLY for threads whose
# root comment is ours AND whose last comment is by us or the PR author — never resolve a thread that waits
# on a named third party (WORKSPACE.md § Rules). Thread state is cursor-paginated; the `replied` ledger row is
# written only when at least one reply actually landed. Bodies get the same outbound lint as reviews (outbound_lint.py).
set -uo pipefail
KIT="$(cd "$(dirname "$0")/../../.." && pwd)"
# shellcheck source=../../_lib/portable.sh
. "$KIT/skills/_lib/portable.sh"  # claim_owner — the digest lock below needs exclusive create, not a plain `mkdir`
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"  # github.sandbox_token_prefix, if any
# the workspace's .context/ (#74) the way every kit script finds it (kit_profile.py context), never from this
# script's location: on a plugin install that is Claude Code's plugin cache, wiped on update. PR_REVIEW_HOME overrides.
CTX=$(python3 "$KIT/context-db/bin/kit_profile.py" context)
[ -n "${PR_REVIEW_HOME:-}" ] || [ -d "$CTX" ] || { echo "reply-threads.sh: no workspace .context/ found ($CTX) — run from the workspace, or set PR_REVIEW_HOME" >&2; exit 2; }
export PR_REVIEW_HOME=${PR_REVIEW_HOME:-$CTX/state/pr-review}; ROOT=$PR_REVIEW_HOME
# no config.json read here (#48), but the `replied` row lands in $ROOT — refuse before posting rather than lose it
[ -d "$ROOT" ] || { echo "reply-threads.sh: no pr-review state dir $ROOT — setup.sh creates it (or set PR_REVIEW_HOME)" >&2; exit 2; }
# the login is identity, not a config.json key (#48) — the one reader names where to set it when it is missing
ME=$(python3 "$KIT/context-db/bin/kit_profile.py" review-facts --need login | jq -r .login) && [ -n "$ME" ] \
  || { echo "reply-threads.sh: no GitHub login (the kit_profile line above names where to set it)" >&2; exit 2; }
LEDGER=$ROOT/ledger.jsonl
usage(){ echo "usage: reply-threads.sh preview|submit --repo O/R --pr N --head SHA --request FILE [--confirm DIGEST]" >&2; exit 2; }
cmd=${1:-}; shift || usage; repo=""; pr=""; head=""; req=""; confirm=""
while [ $# -gt 0 ]; do case $1 in
  --repo) repo=$2; shift 2;; --pr) pr=$2; shift 2;; --head) head=$2; shift 2;; --request) req=$2; shift 2;; --confirm) confirm=$2; shift 2;; *) usage;; esac; done
[ "$cmd" = preview ] || [ "$cmd" = submit ] || usage
[ -n "$repo" ] && [ -n "$pr" ] && [ -n "$head" ] && [ -f "$req" ] || usage
jq -e '.replies|type=="array" and length>0 and all(.[]; (.thread_id|type=="string" and startswith("PRRT_")) and (.body|type=="string" and length>0) and ((.resolve // false)|type=="boolean") and ((.again // false)|type=="boolean"))' "$req" >/dev/null \
  || { echo "error: request shape invalid ({replies:[{thread_id,body,resolve,again}]})" >&2; exit 2; }
o=${repo%/*}; r=${repo#*/}
# the outbound lint (context-db/bin/outbound_lint.py, the same one submit-review.sh calls) — before any gh read:
# local paths, secret shapes, attribution lines and bare tracker keys, each reply body labelled replies[i]. reply-threads.sh appends no footer.
items=$(jq -c '[.replies | to_entries[] | {label: "replies[\(.key)]", text: .value.body}]' "$req")
lerr=$(mktemp)
lout=$(printf '%s' "$items" | python3 "$KIT/context-db/bin/outbound_lint.py" - --surface reply --items 2>"$lerr"); lrc=$?
# every hit is a block on this surface: only exit 0 with an empty stderr passes. Exit 2 with hit lines and an empty
# stderr is a refusal; anything else (stderr text, exit 3, Python's own exit 2 with no hit line) did not check.
if [ $lrc -eq 0 ] && [ ! -s "$lerr" ]; then :
elif [ $lrc -eq 2 ] && [ -n "$lout" ] && [ ! -s "$lerr" ]; then
  { echo "error: the outbound lint refused the replies (one line per hit: class, rule, item, line, matched text; a secret by its kind only) — link the PR/ticket or inline the evidence instead, and drop any secret or attribution line:"
    printf '%s\n' "$lout"; } >&2; rm -f "$lerr"; exit 2
else echo "error: the outbound lint did not check the replies (exit $lrc): $(cat "$lerr")" >&2; rm -f "$lerr"; exit 2
fi
rm -f "$lerr"
live=$(gh api "repos/$repo/pulls/$pr" 2>/dev/null) || { echo "error: cannot read PR" >&2; exit 3; }
live_head=$(jq -r .head.sha <<<"$live"); pr_author=$(jq -r .user.login <<<"$live")
[ "$live_head" = "$head" ] || { echo "error: head moved $head -> $live_head; re-fetch context and re-read the threads first" >&2; exit 3; }
# fresh thread state (cursor-paginated)
q='query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){pullRequest(number:$n){reviewThreads(first:100,after:$c){pageInfo{hasNextPage endCursor}nodes{id isResolved path line root:comments(first:1){nodes{author{login}}} last:comments(last:1){nodes{author{login}}} recent:comments(last:10){totalCount nodes{author{login} body}}}}}}}'
cursor=""; raw=""
while :; do
  if [ -n "$cursor" ]; then page=$(gh api graphql -f query="$q" -F o="$o" -F r="$r" -F n="$pr" -F c="$cursor" 2>/dev/null); else page=$(gh api graphql -f query="$q" -F o="$o" -F r="$r" -F n="$pr" 2>/dev/null); fi
  jq -e '.data.repository.pullRequest.reviewThreads' <<<"$page" >/dev/null 2>&1 || { echo "error: could not read thread state via GraphQL; do not reply from a degraded snapshot" >&2; exit 3; }
  raw+=$(jq -c '.data.repository.pullRequest.reviewThreads.nodes[]?' <<<"$page")$'\n'
  [ "$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.hasNextPage' <<<"$page")" = true ] || break
  cursor=$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.endCursor' <<<"$page")
done
# root = the opener, last = the newest comment (not the last of the first 50), recent = our repeat check
threads=$(jq -sc '[.[] | {id, is_resolved: .isResolved, path, line, root_author: .root.nodes[0].author.login, last_author: .last.nodes[0].author.login, n: .recent.totalCount, recent: [.recent.nodes[]? | {a: .author.login, b: .body}]}]' <<<"$raw")
replied_ids=$(jq -sc --arg r "$repo" --argjson p "$pr" '[.[] | select(.repo==$r and .pr==$p and .status=="replied") | .threads[]?] | unique' "$LEDGER" 2>/dev/null) || replied_ids='[]'
plan=$(jq -c --argjson rids "$replied_ids" --argjson t "$threads" --arg me "$ME" --arg pa "$pr_author" '[.replies[] | . as $rp | ($t | map(select(.id==$rp.thread_id)) | first) as $th |
  {thread_id: $rp.thread_id, body: $rp.body, resolve: ($rp.resolve // false), again: ($rp.again // false), path: $th.path, line: $th.line, root_author: $th.root_author, last_author: $th.last_author, is_resolved: $th.is_resolved,
   problem: (if $th==null then "thread not found on this PR" elif $th.is_resolved then "thread already resolved"
             elif ($rp.again // false | not) and $th.last_author==$me and ($th.n > 1 or ($rids | index($th.id))) then "already replied: the last comment of the thread is ours (set \"again\": true to reply anyway)"
             elif ($rp.again // false | not) and any($th.recent[]; .a==$me and (.b|gsub("^\\s+|\\s+$";""))==($rp.body|gsub("^\\s+|\\s+$";""))) then "already replied: a recent comment of ours has this body (set \"again\": true to reply anyway)"
             elif ($rp.resolve // false) and $th.root_author!=$me then "resolve refused: root comment is by \($th.root_author), not us"
             elif ($rp.resolve // false) and ($th.last_author|IN($me,$pa)|not) then "resolve refused: last comment is by \($th.last_author) (third party) — the open thread is the gate"
             else "" end)}]' "$req")
bad=$(jq -r '[.[] | select(.problem!="")] | length' <<<"$plan")
# the digest covers the request, never live thread state: a reply that landed must not change it (the lock would miss the retry)
digest=$(jq -c --arg r "$repo" --arg p "$pr" --arg h "$head" '[$r,$p,$h,[.replies[] | {thread_id, body, resolve: (.resolve // false), again: (.again // false)}]]' "$req" | sha256sum | cut -c1-64)
if [ "$cmd" = preview ] || [ "$bad" != 0 ]; then
  echo "== reply preview for $repo#$pr @ ${head:0:9}"
  jq -r '.[] | "  - \(.thread_id) \(.path // "?"):\(.line // "?") root=\(.root_author // "?") last=\(.last_author // "?") resolve=\(.resolve)\(if .problem!="" then "  !! " + .problem else "" end)\n      \(.body|split("\n")|join("\n      "))"' <<<"$plan"
  [ "$bad" != 0 ] && { echo "error: $bad reply/replies refused — fix the request"; exit 2; }
  echo "digest: $digest"; echo "submit with: reply-threads.sh submit --repo $repo --pr $pr --head $head --request $req --confirm $digest"; exit 0
fi
[ "$confirm" = "$digest" ] || { echo "error: --confirm does not match current digest $digest" >&2; exit 4; }
lock="$ROOT/.submitted/reply-$digest"; mkdir -p "$ROOT/.submitted"
# the same two gates as submit-review.sh: an existing dir refuses (a batch submitted earlier), and of
# two concurrent submits only the one that creates $lock/claimed holds the lock.
{ mkdir "$lock" 2>/dev/null && claim_owner "$lock/claimed"; } || { echo "error: this exact batch was already submitted ($lock)" >&2; exit 5; }
mrep='mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t,body:$b}){comment{databaseId url}}}'
mres='mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}'
ok=0; failed=0; done_ids=()
while IFS= read -r item; do
  tid=$(jq -r .thread_id <<<"$item"); body=$(jq -r .body <<<"$item"); res=$(jq -r .resolve <<<"$item")
  out=$(gh api graphql -f query="$mrep" -F t="$tid" -f b="$body" 2>"$lock/err-$tid") || { echo "  FAILED reply $tid: $(head -c 300 "$lock/err-$tid")"; failed=$((failed+1)); continue; }
  url=$(jq -r '.data.addPullRequestReviewThreadReply.comment.url' <<<"$out"); ok=$((ok+1)); done_ids+=("$tid")
  line="  replied $tid → $url"
  if [ "$res" = "true" ]; then
    if gh api graphql -f query="$mres" -F t="$tid" >/dev/null 2>>"$lock/err-$tid"; then line="$line · resolved"; else line="$line · RESOLVE FAILED"; fi
  fi
  echo "$line"
done < <(jq -c '.[]' <<<"$plan")
echo "status: $([ $failed = 0 ] && echo submitted || echo partial) · replies $ok · failed $failed"
if [ "$ok" -ge 1 ]; then
  ( flock 9; jq -nc --arg repo "$repo" --argjson pr "$pr" --arg head "$head" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson n "$ok" --argjson ids "$(printf '%s\n' "${done_ids[@]}" | jq -R . | jq -sc .)" '{repo:$repo, pr:$pr, head:$head, status:"replied", ts:$ts, replies:$n, threads:$ids}' >> "$LEDGER" ) 9>"$ROOT/.ledger.lock"
else
  rm -rf "$lock"   # nothing landed — release the batch lock so a corrected request can be submitted
fi
[ $failed = 0 ]
