#!/bin/bash
# reply.sh <owner/repo> <pr> <thread-id> <body-file> [--resolve] [--again] — one short reply in a review thread of our OWN PR.
#   <thread-id> is the thread's GraphQL node id (PRRT_…). <body-file> holds the reply without the footer.
# Refuses (nothing posted) when: the thread's last comment is ours and --again is absent (exit 1); the body is over 60
#   words or holds a diff (a ```diff / ```patch fence, a `diff --git` or `@@` line) (exit 1); the footer cannot be
#   resolved (exit 2); public-text-check hits or could not run (exit 1 / exit 3). Rules: reference/rules.md § Replies.
# Appends the session footer as the last line, runs public-text-check on the final text, posts in the thread, resolves
#   with --resolve (the caller has checked the always-on resolve rule: the opener approved after our last reply), and
#   prints the reply's URL.
# Identity: PR_WATCH_SELF, else WORKSPACE_GITHUB_LOGIN, else `gh api user`. Footer: `kit_profile.py footer`.
# Exit 0 = posted (and resolved when asked); 1 = refused by a rule above; 2 = usage, unreadable body, unresolvable
#   identity or footer, or a failed gh call; 3 = public-text-check could not run.
set -u
usage() { echo "usage: reply.sh <owner/repo> <pr> <thread-id> <body-file> [--resolve] [--again]" >&2; exit 2; }
[ $# -ge 4 ] || usage
R=$1; PR=$2; TID=$3; BODYF=$4; shift 4
resolve=0; again=0
for a in "$@"; do
  case "$a" in --resolve) resolve=1 ;; --again) again=1 ;; *) usage ;; esac
done
case "$R" in */*) ;; *) usage ;; esac
KIT="$(cd "$(dirname "$0")/../.." && pwd)"
[ -r "$BODYF" ] || { echo "reply.sh: cannot read $BODYF" >&2; exit 2; }
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" identity-env)"
ERRF=$(mktemp); FINAL=$(mktemp); trap 'rm -f "$ERRF" "$FINAL"' EXIT

# 1. Length and shape of the body, before any call.
words=$(wc -w <"$BODYF" | tr -d ' ')
if [ "$words" -gt 60 ]; then echo "reply.sh: refused — body is $words words (limit 60); say what fixed it: 'Fixed in <sha7>.'" >&2; exit 1; fi
if grep -Eq '^[[:space:]]*(```+[[:space:]]*(diff|patch)|diff --git |@@ )' "$BODYF"; then
  echo "reply.sh: refused — body holds a diff; never restate the diff, name the commit" >&2; exit 1
fi

# 2. Identity and footer.
if [ -n "${PR_WATCH_SELF:-}" ]; then me=$PR_WATCH_SELF
elif [ -n "${WORKSPACE_GITHUB_LOGIN:-}" ]; then me=$WORKSPACE_GITHUB_LOGIN
else
  me=$(gh api user --jq .login 2>"$ERRF") || { echo "reply.sh: cannot resolve our GitHub login ($(head -1 "$ERRF")) — set PR_WATCH_SELF" >&2; exit 2; }
  [ -n "$me" ] || { echo "reply.sh: empty GitHub login — set PR_WATCH_SELF" >&2; exit 2; }
fi
footer=$(python3 "$KIT/context-db/bin/kit_profile.py" footer 2>/dev/null) || footer=""
[ -n "$footer" ] || { echo "reply.sh: no session footer (no registered session) — register the session first" >&2; exit 2; }

# 3. The thread: its root (first:1) and its last comment (last:1).
Q='query($t:ID!){node(id:$t){... on PullRequestReviewThread{isResolved first:comments(first:1){nodes{author{login}}} last:comments(last:1){nodes{author{login} url}}}}}'
out=$(gh api graphql -f query="$Q" -F t="$TID" --jq '.data.node | [.isResolved, (.first.nodes[0].author.login // ""), (.last.nodes[0].author.login // ""), (.last.nodes[0].url // "")] | @tsv' 2>"$ERRF"); rc=$?
if [ $rc -ne 0 ] || [ -z "$out" ]; then echo "reply.sh: thread $TID lookup failed (exit $rc): $(head -1 "$ERRF")" >&2; exit 2; fi
IFS=$'\t' read -r _ _ last lasturl <<<"$out"
[ -n "$last" ] || { echo "reply.sh: thread $TID has no comments or is not a review thread" >&2; exit 2; }
if [ "$last" = "$me" ] && [ $again -eq 0 ]; then
  echo "reply.sh: refused — the last comment in $TID on $R#$PR is ours ($lasturl); a second reply waits for an answer (--again overrides)" >&2; exit 1
fi

# 4. Final text: body, blank line, footer last; public-text-check on exactly that text.
{ cat "$BODYF"; printf '\n\n%s\n' "$footer"; } >"$FINAL"
python3 "$KIT/context-db/bin/kit_profile.py" public-text-check "$FINAL" --repo "$R"; prc=$?
case $prc in
  0) ;;
  1) echo "reply.sh: refused — public-text-check hits; rewrite the reply generically" >&2; exit 1 ;;
  3) echo "reply.sh: not posted — public-text-check could not run (exit 3)" >&2; exit 3 ;;
  *) echo "reply.sh: public-text-check failed (exit $prc)" >&2; exit 2 ;;
esac

# 5. Post in the thread, then resolve when asked.
M='mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t,body:$b}){comment{url}}}'
url=$(gh api graphql -f query="$M" -F t="$TID" -F b=@"$FINAL" --jq '.data.addPullRequestReviewThreadReply.comment.url' 2>"$ERRF"); rc=$?
if [ $rc -ne 0 ] || [ -z "$url" ]; then echo "reply.sh: post failed (exit $rc): $(head -1 "$ERRF")" >&2; exit 2; fi
echo "$url"
if [ $resolve -eq 1 ]; then
  RM='mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}'
  gh api graphql -f query="$RM" -F t="$TID" >/dev/null 2>"$ERRF" || { echo "reply.sh: posted, but resolve failed: $(head -1 "$ERRF")" >&2; exit 2; }
fi
exit 0
