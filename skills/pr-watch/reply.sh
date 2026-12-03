#!/bin/bash
# reply.sh — a short reply on our OWN PR, never repeated. Three forms (rules: reference/rules.md § Replies):
#   reply.sh <owner/repo> <pr> <thread-id> <body-file> [--resolve] [--again]   reply in a review thread (PRRT_… node id)
#   reply.sh <owner/repo> <pr> <thread-id> --resolve-only                      resolve only: no body, nothing posted
#   reply.sh <owner/repo> <pr> --comment <body-file> [--again]                 answer a top-level (issue) comment
# <body-file> holds the reply without the footer. Refusals post nothing:
#   - the last comment of the thread (or of the PR's top-level comments) is ours and --again is absent;
#   - the body has 0 words, is over 60 words, or holds a diff (a ```diff / ```patch fence, a `diff --git` or `@@` line);
#   - the thread is already resolved (a reply), public-text-check hits.
# On a reply it appends the session footer as the last line, runs public-text-check on exactly that text, posts, resolves
#   with --resolve (the caller has checked the resolve rule: the opener approved after our last reply — then use
#   --resolve-only, since our comment is last), and prints the reply's URL on stdout.
# Identity: PR_WATCH_SELF, else WORKSPACE_GITHUB_LOGIN, else `gh api user`; compared case-insensitively, a trailing
#   `[bot]` ignored. Footer: `kit_profile.py footer` (a registered session is needed).
# Exit 0 = done (posted, and resolved when asked); 1 = refused by a rule above (hits of public-text-check included);
#   2 = usage, unreadable body, unresolvable identity or footer, a failed gh call, public-text-check failing to run
#   for a reason other than exit 3; 3 = public-text-check could not load the env store (nothing posted).
#   Nothing is posted on a non-zero exit EXCEPT exit 2 after --resolve: the reply is then already posted (its URL is on
#   stdout, the message says "posted, but resolve failed") and only the resolve failed — never post it again.
set -u
usage() { echo "usage: reply.sh <o/r> <pr> <thread-id> <body-file> [--resolve] [--again] | <o/r> <pr> <thread-id> --resolve-only | <o/r> <pr> --comment <body-file> [--again]" >&2; exit 2; }
[ $# -ge 4 ] || usage
R=$1; PR=$2; mode=thread; TID=""; BODYF=""
case "$R" in */*) ;; *) usage ;; esac
case "$PR" in ''|*[!0-9]*) usage ;; esac
if [ "$3" = --comment ]; then mode=comment; BODYF=$4; shift 4
elif [ "$4" = --resolve-only ]; then mode=resolve; TID=$3; shift 4
else TID=$3; BODYF=$4; shift 4; fi
resolve=0; again=0
for a in "$@"; do
  case "$a" in
    --resolve) [ $mode = thread ] || usage; resolve=1 ;;
    --again) [ $mode = resolve ] && usage; again=1 ;;
    *) usage ;;
  esac
done
KIT="$(cd "$(dirname "$0")/../.." && pwd)"
ERRF=$(mktemp); FINAL=$(mktemp); trap 'rm -f "$ERRF" "$FINAL"' EXIT
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" identity-env)"
norm() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sed 's/\[bot\]$//'; }

# 1. Body shape, before any call.
if [ $mode != resolve ]; then
  [ -r "$BODYF" ] || { echo "reply.sh: cannot read $BODYF" >&2; exit 2; }
  words=$(wc -w <"$BODYF" | tr -d ' ')
  if [ "$words" -eq 0 ]; then echo "reply.sh: refused — empty body; say 'Fixed in <sha7>.'" >&2; exit 1; fi
  if [ "$words" -gt 60 ]; then echo "reply.sh: refused — body is $words words (limit 60); say what fixed it: 'Fixed in <sha7>.'" >&2; exit 1; fi
  if grep -Eq '^[[:space:]]*(```+[[:space:]]*(diff|patch)|diff --git |@@ )' "$BODYF"; then
    echo "reply.sh: refused — body holds a diff; never restate the diff, name the commit" >&2; exit 1
  fi
fi

# 2. Identity (not needed to resolve only).
if [ $mode != resolve ]; then
  if [ -n "${PR_WATCH_SELF:-}" ]; then me=$PR_WATCH_SELF
  elif [ -n "${WORKSPACE_GITHUB_LOGIN:-}" ]; then me=$WORKSPACE_GITHUB_LOGIN
  else
    me=$(gh api user --jq .login 2>"$ERRF") || { echo "reply.sh: cannot resolve our GitHub login ($(head -1 "$ERRF")) — set PR_WATCH_SELF" >&2; exit 2; }
    [ -n "$me" ] || { echo "reply.sh: empty GitHub login — set PR_WATCH_SELF" >&2; exit 2; }
  fi
  me=$(norm "$me")
fi

# 3. The last comment (and, for a thread, whether it is resolved).
isres=false
if [ $mode = comment ]; then
  gh api "repos/$R/issues/$PR/comments?per_page=100" --paginate --jq '.[] | (.user.login // "")' >"$FINAL" 2>"$ERRF"; rc=$?
  if [ "$rc" -ne 0 ]; then echo "reply.sh: reading $R#$PR comments failed (exit $rc): $(head -1 "$ERRF")" >&2; exit 2; fi
  # Bots comment after us (review bot, CI, coverage): skip them, or a bot line would hide that our comment is the last.
  botnames=$(python3 "$KIT/context-db/bin/kit_profile.py" get github.bots 2>"$ERRF"); rc=$?
  if [ $rc -ne 0 ]; then echo "reply.sh: cannot read github.bots (exit $rc): $(head -1 "$ERRF")" >&2; exit 2; fi
  rbot=${PR_WATCH_BOT_LOGIN:-}
  if [ -z "$rbot" ]; then
    rbot=$(python3 "$KIT/context-db/bin/kit_profile.py" get github.review_bot 2>"$ERRF"); rc=$?
    if [ $rc -ne 0 ]; then echo "reply.sh: cannot read github.review_bot (exit $rc): $(head -1 "$ERRF")" >&2; exit 2; fi
  fi
  botlist=$(printf '%s\n' "$rbot" | tr -d '"'; printf '%s' "$botnames" | tr -d '[]" ' | tr ',' '\n')
  last=""
  while IFS= read -r l; do
    n=$(norm "$l")
    case "$(printf '%s' "$l" | tr '[:upper:]' '[:lower:]')" in *\[bot\]) continue ;; esac
    [ -n "$n" ] && printf '%s\n' "$botlist" | tr '[:upper:]' '[:lower:]' | sed 's/\[bot\]$//' | grep -qxF -- "$n" && continue
    last=$l
  done <"$FINAL"
  where="$R#$PR"
else
  Q='query($t:ID!){node(id:$t){... on PullRequestReviewThread{isResolved last:comments(last:1){nodes{author{login}}}}}}'
  out=$(gh api graphql -f query="$Q" -f t="$TID" --jq '.data.node | "\(.isResolved)", (.last.nodes[0].author.login // "")' 2>"$ERRF"); rc=$?
  if [ $rc -ne 0 ] || [ -z "$out" ]; then echo "reply.sh: thread $TID lookup failed (exit $rc): $(head -1 "$ERRF")" >&2; exit 2; fi
  isres=$(printf '%s\n' "$out" | sed -n 1p); last=$(printf '%s\n' "$out" | sed -n 2p)
  where="thread $TID"
  [ "$isres" = true ] || [ "$isres" = false ] || { echo "reply.sh: $TID is not a review thread" >&2; exit 2; }
fi
if [ $mode = resolve ]; then
  [ "$isres" = true ] && { echo "reply.sh: $TID is already resolved" >&2; exit 0; }
else
  if [ "$isres" = true ]; then echo "reply.sh: refused — $where is already resolved" >&2; exit 1; fi
  if [ -n "$last" ] && [ "$(norm "$last")" = "$me" ] && [ $again -eq 0 ]; then
    echo "reply.sh: refused — the last comment in $where ($R#$PR) is ours; a second reply waits for an answer (--again overrides)" >&2; exit 1
  fi
fi

if [ $mode != resolve ]; then
  # 4. Footer and public-text-check on exactly the text posted.
  footer=$(python3 "$KIT/context-db/bin/kit_profile.py" footer 2>/dev/null) || footer=""
  [ -n "$footer" ] || { echo "reply.sh: no session footer (no registered session) — register the session first" >&2; exit 2; }
  { cat "$BODYF"; printf '\n\n%s\n' "$footer"; } >"$FINAL"
  python3 "$KIT/context-db/bin/kit_profile.py" public-text-check "$FINAL" --repo "$R" >&2; prc=$?
  case $prc in
    0) ;;
    1) echo "reply.sh: refused — public-text-check hits; rewrite the reply generically" >&2; exit 1 ;;
    3) echo "reply.sh: not posted — public-text-check could not run (exit 3)" >&2; exit 3 ;;
    *) echo "reply.sh: public-text-check failed (exit $prc)" >&2; exit 2 ;;
  esac
  # 5. Post.
  if [ $mode = comment ]; then
    url=$(gh api "repos/$R/issues/$PR/comments" -F body=@"$FINAL" --jq .html_url 2>"$ERRF"); rc=$?
  else
    M='mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t,body:$b}){comment{url}}}'
    url=$(gh api graphql -f query="$M" -f t="$TID" -F b=@"$FINAL" --jq '.data.addPullRequestReviewThreadReply.comment.url' 2>"$ERRF"); rc=$?
  fi
  if [ $rc -ne 0 ] || [ -z "$url" ]; then echo "reply.sh: post failed (exit $rc): $(head -1 "$ERRF")" >&2; exit 2; fi
  echo "$url"
fi
if [ $resolve -eq 1 ] || [ $mode = resolve ]; then
  RM='mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}'
  gh api graphql -f query="$RM" -f t="$TID" >/dev/null 2>"$ERRF" || { echo "reply.sh: posted, but resolve failed: $(head -1 "$ERRF")" >&2; exit 2; }
fi
exit 0
