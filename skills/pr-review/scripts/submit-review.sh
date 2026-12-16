#!/usr/bin/env bash
# submit-review.sh preview|submit|post --repo O/R --pr N --head SHA --request FILE [--confirm DIGEST] [--auto] [--auto-comment [--triage FILE]] [--list-waits "S1 S2 S3"] · anchors (below) · body --request FILE --event COMMENT|APPROVE
# request FILE: {"event":"COMMENT|APPROVE|REQUEST_CHANGES","body":"…","comments":[{"path":"…","line":N,"side":"RIGHT","body":"…"}]}
# preview: validates and writes nothing (not even the ledger), injects the snapshot marker (no footer — owner decision 2026-09-19: attribution text only costs the reader), prints the exact payload and its digest:
#          every inline comment in full (path:line [side], then each body line indented 6 spaces), and a warning for one over 350 characters.
#          --confirm proves "the request and head are unchanged since preview", not "a person read it": the person reads the preview.
# submit:  refuses unless --confirm matches the digest, the live head still equals --head, and this
#          digest has not been submitted before; posts ONE review atomically (GitHub rejects the whole
#          review with 422 if any comment cannot be anchored, so nothing half-lands); verifies afterwards.
# exits (the one table of this script's codes; reference/runner.md points here, every caller branches on them):
#   0 posted (or preview ok)
#   2 request or config refused (shape, lint or a lint-exempt path not in GitHub's file list, body rule, flags, a bad --list-waits,
#      a path outside the diff, an inline anchor outside its file's patch: the one error line names each; a file with no patch in the listing is not checked)
#   3 the head moved, or the PR is closed: re-fetch the context and re-review the delta; nothing posted
#   4 --confirm does not match the digest
#   5 this digest was already submitted: the lock stays and a second submit never POSTs (names the lock and the review id)
#   6 the server rejected the POST with a 4xx (not 408, not a transient one of 10): nothing landed, the lock is freed, a
#      `post_failed` row (gh rc, the first 200 characters of the error) is appended (one it cannot write is printed)
#   7 uncertain: the POST got no answer with a review id (timeout, network, 5xx) and no new review of ours with this body is
#      listed after 3 reads: `uncertain` row, the lock stays. A POST answered with an id is exit 0 (`note: … not listed yet`)
#   8 the auto/auto-comment gate or mode refused
#   9 posted, ledger write failed: ledger-append.sh refused the posted row; the run prints it and the lock stays
#   10 retry: a GitHub read failed (the PR, its files, the pre-POST review list, the head re-read), or the POST got a 401,
#      429 or a 403 naming a rate limit: nothing posted, lock free, a `post_failed` row with "transient": true is appended
#   11 uncertain, ledger write failed: a 7 whose `uncertain` row was refused; it is printed, the lock stays
#          What the unattended caller does: exit 6 -> the lock is free, but stop and leave the head to the person (its
#          `post_failed` row says why; pr-scan starts neither unattended path on it). Exit 5 -> stop, nothing to do.
#          Exit 10 -> stop; a later tick tries again (pr-scan blocks the head at three transient `post_failed` rows on it).
#          Never a second submit of the same head within one tick, after any exit. Exit 7 -> hold: submit nothing for that
#          digest (pr-scan shows `needs you (post uncertain)`); the interactive walk reads the PR's reviews on GitHub. A review
#          of ours with this body is there -> nothing to do. None -> release the lock with
#          `rm -rf "$PR_REVIEW_HOME/.submitted/<digest>"` (the path is printed with exit 7 and exit 5), then `submit` again.
#          Only a 7 leads there: after an exit 0, 9 or a `not listed yet` note the id came back, the review landed, and its
#          lock is never released. Exit 3 -> re-fetch, re-review the new head (a closed PR: post nothing).
#          Exit 9 -> stop every unattended post this tick, tell the user, append the printed row with ledger-append.sh once
#          the ledger is writable (the review is on GitHub; never submit it again). Exit 11 -> stop every unattended post this
#          tick and tell the user: unknown whether the review landed; check GitHub for a review of ours with this body,
#          append the printed `uncertain` row once the ledger is writable, then settle it as a 7. Exit 2, 4, 8 -> the step
#          that refused. A head blocked by `post_failed` rows (one from an exit 6, or three transient ones) is cleared by a
#          person: post from the interactive walk (this script never reads those rows; the posted row wins), or a new head.
#          A failed POST is not proof that nothing landed (a timeout can follow a stored review, and the list lags a fresh one).
#          So before the POST the script lists this login's review ids on the head (a failed list is exit 10, nothing posted); after
#          a non-4xx failure it reads the list again up to 3 times (waits from --list-waits "S1 S2 S3", default "2 4 8" seconds, one
#          non-negative integer per read; anything else exits 2) and takes a review whose id was not in the pre-POST list, on this
#          head, whose body equals the payload's body (marker included; CRLF and trailing whitespace ignored on both sides): the
#          POST landed, the lock stays, the ledger row is written and the run reports it as submitted. No clock is compared.
#          Every row after the POST goes through ledger-append.sh, the one writer; a POST answered with a review id writes the
#          posted row (reviewed, auto_approved, auto_commented, auto_approved_clean, + a shadow row) BEFORE the verify read.
# post:    preview and submit in one run, for --auto or --auto-comment only (exit 2 otherwise, and with --confirm): prints the
#          preview, then submits that digest. Every check and gh read runs once (one clean gate per unattended post, #783),
#          but the head, read again right before the POST;
#          a refusal exits where preview would, and a clean_pending refusal is ledgered as submit's is. Caller: scripts/post.sh.
# body: the body rules of the --auto-comment path ("Checked and fine", the body limits, an APPROVE's scope line and attribution wording) for EVENT, offline: no gh call,
#       no config or ledger read, no write. Exit 0, or 2 with the post's own error line. post.sh --check calls it; the post path calls the same functions.
# anchors: the anchor check against the bundle, no gh call, no workspace read: every comment path must have a
#          DIR/<path>.patch (DIR is the bundle's diffs/; a path bundle.json lists with a null diff is noted, not checked) and each
#          anchor must sit in a hunk of it, by the same rule as the live check below. Exit 0, or 2 with one error line.
# every path refuses a body that says "Checked and fine" (exit 2). preview warns on a body over about 300 characters beside inline comments
#          and on "Not checked" next to a CI phrase; --auto-comment refuses both (exit 2). --auto also refuses an inline comment, a body over
#          3 lines or 300 characters, and attribution wording (exit 2); an --auto-comment APPROVE refuses the same body (exit 2).
#          review-writing.md § Body is the rule.
# --auto:  the trivial-PR auto-approve path (or PR_REVIEW_AUTO=1). Refuses unless auto_approve.mode == "live" AND
#          trivial-check.py --head <sha> says eligible on the exact head being approved. Ledger status auto_approved.
#          It also refuses (exit 8, before any gh read) unless the bundle beside --request shows every touched file:
#          bundle.json there, no symlink, one document whose manifest names this repo, PR and head, with a `coverage` record,
#          coverage.files_complete true and coverage.unreadable empty (agents/auto-runner.md falls back on the same three);
#          an unreadable entry that is not an object with a non-empty string path refuses too.
# --auto-comment: the unattended auto-COMMENT path for direct review requests (or PR_REVIEW_AUTO_COMMENT=1).
#          Refuses unless the request event is "COMMENT" (or "APPROVE" on a clean sheet, below; never
#          REQUEST_CHANGES on this path), auto_comment.mode == "live", and the live PR author is not the user
#          (never the user's own PR unless PR_REVIEW_ALLOW_OWN=1, COMMENT only). Ledger status auto_commented. Mutually exclusive with --auto.
#          APPROVE under --auto-comment (needs --triage FILE = the runner's triage.json, with the runner's
#          sheet.json + traps.json beside it) is allowed only when auto_comment.approve_on_clean is "live" AND the
#          sheet is CLEAN. This header is the one home of that definition; every other file points here. The key is
#          off (default) | shadow | live, beside auto_comment.mode, which must be live for any post; an object
#          {"mode": "live"} reads as its .mode; any other value exits 2 naming the key (kit-health reports it). The
#          path runs off -> shadow (the COMMENT plus the gate's verdict in the ledger) -> live. Clean means all of
#          these, re-read on the exact --head (one missing read = refuse, never assume):
#            * the sheet: triage.json is [] (no finding of any severity, a NIT included); sheet.json beside it names
#              this repo/pr and THIS head (a sheet written on an earlier head is stale; fetch-context.sh also deletes
#              the runner files when the head moves), with recommend "APPROVE-if-user-agrees", needs "nothing",
#              unverified_traps and demoted empty (lists, counted by length; a bare 0 also reads); traps.json holds
#              no unverified row; the request has no inline comments;
#            * the bundle beside the triage (local reads, no gh call): bundle.json as under --auto (this PR at this head,
#              a coverage record, files_complete true); every coverage.unreadable path named in sheet.json's
#              settled_unreadable list (the runner read it, agents/review-runner.md step 1; a sheet without the list
#              settles nothing); no repo-rules/ row in skipped.tsv but `absent`; a touched root CLAUDE.md or AGENTS.md
#              (not added) has its base/ copy (agents/review-runner.md step 2, the rule-file cap);
#            * required checks: the base branch's required contexts (classic branch protection, rulesets via
#              rules/branches/<base>, the branch summary) each a completed success check-run or success status on
#              the head; a required check not reported yet refuses; skipped/neutral count as green only for checks
#              that are not required; any other check pending or red, a red combined status, or a head with no
#              checks at all refuses. A ruleset-only branch (protection answers 404 "Branch not protected", the
#              branch summary says protected: true) is read from rules/branches/<base>; only an unreadable payload
#              (403, a 404 with another message, a failed rulesets read) refuses and says so;
#            * dismiss stale reviews on the base (classic dismiss_stale_reviews or a ruleset's
#              dismiss_stale_reviews_on_push), else the APPROVE would survive every later push: off or unknown makes
#              live refuse with "enable dismiss stale reviews on <base>, or keep approve_on_clean: shadow", and shadow
#              record the same line in its verdict;
#            * PR state: not a draft, no unresolved review thread (outdated ones included), no reviewer whose latest
#              review is CHANGES_REQUESTED, live author != login, mergeable_state clean, or blocked when protection
#              requires N approvals and fewer than N are present (the block is the missing approval); any other
#              blocked cannot be told apart from a signature/deployment/ruleset block, so it refuses and says so;
#              unknown (GitHub still computing) refuses too.
#          The head is re-read right before the POST (moved -> exit 3, unreadable -> exit 10, nothing posted; `post` does
#          this before every POST, a COMMENT or an --auto APPROVE too) and the review is pinned to it
#          via commit_id. Any miss refuses (exit 8) with one line naming every reason. A refusal only because required
#          checks are still running (nothing red, no other reason; mergeable_state unstable or blocked meanwhile counts
#          as the same cause) is ledgered clean_pending for the head, once per head, by `submit ... --confirm
#          pending` (preview writes nothing). The retry is bounded: once the head's first clean_pending row is older
#          than auto_comment.approve_pending_hours (default 6) the refusal names "checks still pending after <n>h"
#          and is permanent for that head; a ledger the script cannot read counts as past the bound (the refusal names
#          it, nothing is appended). Any other refusal is permanent. What the main session does with each is in
#          skills/pr-review/reference/runner.md step 2, the one home of that action. Modes: off - a clean sheet
#          posts the plain COMMENT; live - the APPROVE is posted, ledger auto_approved_clean; shadow - the main
#          session posts the COMMENT exactly as off would, with --triage; the script evaluates the same gate beside
#          it and, once the COMMENT is posted, ledgers shadow_approve_clean (would approve) or shadow_approve_refused
#          (+ reason); an APPROVE request under shadow is refused. Any finding (even a NIT) keeps the COMMENT; a STOP
#          keeps on_stop.
# lint:    body, inline comments and the config footer go through context-db/bin/outbound_lint.py --surface review before
#          any gh read: a local path, a secret shape, an attribution line or a bare tracker key that is not a link is
#          refused (exit 2), each hit printed with its rule, its item (body, comments[i], config footer) and line. A
#          file the PR itself changes under .claude/, .context/ or .worktrees/ passes (the rule: outbound_lint.py's
#          module doc) and is named in a note: the bundle's files.json beside --request proposes it (only when the lint
#          refused on local paths alone, and manifest.json, one document, names this repo, PR and head; neither may be
#          a symlink), and GitHub's live file list, read before anything posts, must hold every exempted path, else
#          exit 2 and nothing posts. --auto and --auto-comment take the same exemption: it rests on the live list.
set -uo pipefail
# anchor_errors PATCHMAP-JSON REQUEST: one `; `-joined line naming every inline anchor outside its file's patch ({path: patch}; a
# path with a null patch is not checked). The one copy of the anchor rule: the live check below and `anchors` (post.sh) call it.
anchor_errors(){ jq -r --argjson pm "$1" '
  def hunks($p; $side): [$p | scan("(?m)^@@ -(\\d+)(?:,(\\d+))? \\+(\\d+)(?:,(\\d+))? @@")
    | if $side == "LEFT" then [(.[0]|tonumber), ((.[1] // "1")|tonumber)] else [(.[2]|tonumber), ((.[3] // "1")|tonumber)] end]
    | to_entries | map({i: .key, a: .value[0], n: .value[1]});
  def hix($n; $h): first($h[] | select($n >= .a and $n < (.a + .n)) | .i) // null;
  [.comments | to_entries[] | .key as $i | .value as $c | ($pm[$c.path]) as $p | select($p != null)
    | ($c.side // "RIGHT") as $s | ($c.start_side // "RIGHT") as $ss
    | hix($c.line; hunks($p; $s)) as $e
    | (if $c.start_line then hix($c.start_line; hunks($p; $ss)) else null end) as $b
    | "comment \($i + 1) \($c.path):\($c.line)" as $at
    | (if $e == null then "\($at) [\($s)] (line) is outside the patch" else empty end),
      (if $c.start_line then
         (if $b == null then "\($at) start_line \($c.start_line) [\($ss)] is outside the patch"
          elif $e != null and $b != $e then "\($at) range \($c.start_line)-\($c.line) crosses hunks"
          else empty end)
       else empty end)] | join("; ")' "$2"; }
# The body rules (review-writing.md § Body), the one copy: the post path below and `body` (post.sh --check) call these.
# body_empty_comment REQ EVENT: a COMMENT with no body and no inline comment is never posted (exit code 2 and the error line, or 0)
body_empty_comment(){
  if [ "$2" = COMMENT ] && [ "$(jq -r '(.body|length)==0 and (.comments|length)==0' "$1")" = true ]; then
    echo "error: empty COMMENT review" >&2; return 2; fi; }
# body_checked_fine REQ: "Checked and fine" is never posted, on any path (exit code 2 and the error line, or 0)
body_checked_fine(){
  if [ "$(jq -r '(.body | test("checked and fine"; "i"))' "$1")" = true ]; then
    echo "error: the body says \"Checked and fine\" — review-writing.md § Body (rule 6): never post it; the trail stays in the ledger and the KB" >&2; return 2; fi; }
# body_warn REQ: prints the body limits of #777 item 11 one `; `-joined line (empty = none): preview warns, --auto-comment refuses
body_warn(){ jq -r '"\\b(ci|tests?|pipelines?|lint(ing)?|e2e|workflows?|required checks?|ci build|(the )?build (is |was )?(red|pending|failing|broken))\\b" as $ci
  | [ (if (.comments|length) > 0 and (.body|length) > 300 then "a body of \(.body|length) characters beside \(.comments|length) inline comment(s) (limit about 300)" else empty end),
  (if (.body | (any(match("not\\s+checked[^\n]{0,80}(\n[^\n]{0,80})?"; "gi").string; test($ci; "i")) or test($ci + "[^\n]{0,80}not\\s+checked"; "i"))) then "\"Not checked\" next to a CI phrase (ci, tests, pipeline, lint, e2e, workflow, required checks, the build is red/pending/failing) — pending or red CI is never a \"Not checked\" item" else empty end) ] | join("; ")' "$1"; }
# body_approve_rules REQ AUTO: an unattended APPROVE is a scope line only (review-writing.md § Body; agents/auto-runner.md): a body of
# at most 3 lines and 300 characters, no attribution wording, and under --auto (AUTO=1) no inline comment. Return 2 and the error line, or 0.
body_approve_rules(){
  local autobad
  autobad=$(jq -r --arg auto "$2" '[ (if $auto == "1" and (.comments|length) > 0 then "an inline comment" else empty end),
    (if (.body | rtrimstr("\n") | split("\n") | length) > 3 then "a body over 3 lines" else empty end),
    (if (.body|length) > 300 then "a body over 300 characters" else empty end),
    (if (.body | test("\\bauto[- ]?approv|\\b(auto|ai)[- ]generated|\\bby (a |the )?([a-z-]+ )?bot\\b|\\bbot[- ](approv|review)"; "i")) then "attribution wording (auto-approved, AI-generated, by a bot)" else empty end) ] | join(", ")' "$1")
  [ -z "$autobad" ] || { echo "error: $( [ "$2" = 1 ] && echo --auto || echo --auto-comment) refuses the APPROVE: $autobad — an unattended approve is a scope line of at most 3 lines and 300 characters$( [ "$2" = 1 ] && echo ', no inline comment') (review-writing.md § Body)" >&2; return 2; }
  return 0; }
# body: post.sh's local check of the draft body, the rules the --auto-comment path applies for EVENT (COMMENT or APPROVE), in the
# post's order (the empty-body rule holds for both events: a refused APPROVE posts as a COMMENT); no gh call, no ledger or config read, no write. Exit 0, or 2 with the post's own error line.
if [ "${1:-}" = body ]; then
  shift; req=""; ev=""
  while [ $# -gt 0 ]; do case $1 in
    --request) [ $# -ge 2 ] || { echo "usage: submit-review.sh body --request FILE --event COMMENT|APPROVE" >&2; exit 2; }; req=$2; shift 2;;
    --event) [ $# -ge 2 ] || { echo "usage: submit-review.sh body --request FILE --event COMMENT|APPROVE" >&2; exit 2; }; ev=$2; shift 2;;
    *) echo "usage: submit-review.sh body --request FILE --event COMMENT|APPROVE" >&2; exit 2;; esac; done
  [ -f "$req" ] && { [ "$ev" = COMMENT ] || [ "$ev" = APPROVE ]; } || { echo "usage: submit-review.sh body --request FILE --event COMMENT|APPROVE" >&2; exit 2; }
  jq -e 'type=="object" and (.body|type=="string") and (.comments|type=="array")' "$req" >/dev/null 2>&1 \
    || { echo "error: request shape invalid (body, comments)" >&2; exit 2; }
  body_empty_comment "$req" COMMENT || exit 2  # for either event: an APPROVE the gate refuses (exit 8) falls back to a COMMENT with this body
  body_checked_fine "$req" || exit 2
  bw=$(body_warn "$req")
  [ -z "$bw" ] || { echo "error: --auto-comment refuses the request: $bw — review-writing.md § Body" >&2; exit 2; }
  [ "$ev" != APPROVE ] || body_approve_rules "$req" 0 || exit 2
  exit 0
fi
# anchors: post.sh's local check against the bundle, no gh call and no workspace read (the header, `anchors`)
if [ "${1:-}" = anchors ]; then
  shift; req=""; dd=""
  while [ $# -gt 0 ]; do case $1 in
    --request) [ $# -ge 2 ] || { echo "usage: submit-review.sh anchors --request FILE --diffs DIR" >&2; exit 2; }; req=$2; shift 2;;
    --diffs) [ $# -ge 2 ] || { echo "usage: submit-review.sh anchors --request FILE --diffs DIR" >&2; exit 2; }; dd=$2; shift 2;;
    *) echo "usage: submit-review.sh anchors --request FILE --diffs DIR" >&2; exit 2;; esac; done
  [ -f "$req" ] && [ -d "$dd" ] && [ ! -L "$dd" ] || { echo "usage: submit-review.sh anchors --request FILE --diffs DIR (a request file and the bundle's diffs/ directory)" >&2; exit 2; }
  jq -e '.comments|type=="array" and all(.[]; (.path|type=="string") and (.line|type=="number"))' "$req" >/dev/null 2>&1 \
    || { echo "error: request shape invalid (comments[{path,line,…}])" >&2; exit 2; }
  bj="$(dirname "$dd")/bundle.json"; pm='{}'; miss=""
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    case "/$p/" in */../*|*/./*|//*) miss+="${miss:+; }$p: not a path inside the diff"; continue;; esac
    f="$dd/$p.patch"
    if [ -f "$f" ] && [ ! -L "$f" ]; then pm=$(jq -c --arg p "$p" --rawfile t "$f" '. + {($p): $t}' <<<"$pm") || exit 2
    elif [ ! -L "$f" ] && [ -f "$bj" ] && [ "$(jq -r --arg p "$p" 'any(.files[]?; .filename == $p and .diff == null)' "$bj" 2>/dev/null)" = true ]; then
      pm=$(jq -c --arg p "$p" '. + {($p): null}' <<<"$pm"); echo "note: anchors not checked, the bundle has no patch for: $p" >&2
    else miss+="${miss:+; }$p: no diffs/$p.patch, the path is not in the PR's diff"; fi
  done < <(jq -r '[.comments[].path] | unique | .[]' "$req")
  bad=$(anchor_errors "$pm" "$req") || bad="the anchor check could not read the request"
  bad="${miss}${miss:+${bad:+; }}${bad}"
  [ -z "$bad" ] || { echo "error: inline anchor not in the bundle's diffs/ (a path with no patch there, a line or start_line outside a hunk on its own side, or a range whose two ends sit in different hunks): $(printf '%s' "$bad" | tr -d '\000-\037\177')" >&2; exit 2; }
  exit 0
fi
KIT="$(cd "$(dirname "$0")/../../.." && pwd)"
# shellcheck source=../../_lib/portable.sh
. "$KIT/skills/_lib/portable.sh"  # claim_owner — the digest lock below needs exclusive create, not a plain `mkdir`
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"  # github.sandbox_token_prefix, if any
# the workspace's .context/ (#74) the way every kit script finds it (kit_profile.py context), never from this
# script's location: on a plugin install that is Claude Code's plugin cache, wiped on update. PR_REVIEW_HOME overrides.
CTX=$(python3 "$KIT/context-db/bin/kit_profile.py" context)
[ -n "${PR_REVIEW_HOME:-}" ] || [ -d "$CTX" ] || { echo "submit-review.sh: no workspace .context/ found ($CTX) — run from the workspace, or set PR_REVIEW_HOME" >&2; exit 2; }
export PR_REVIEW_HOME=${PR_REVIEW_HOME:-$CTX/state/pr-review}; ROOT=$PR_REVIEW_HOME
# the login is identity, not a config.json key (#48) — the one reader names where to set it when it is missing
ME=$(python3 "$KIT/context-db/bin/kit_profile.py" review-facts --need login | jq -r .login) && [ -n "$ME" ] \
  || { echo "submit-review.sh: no GitHub login (the kit_profile line above names where to set it)" >&2; exit 2; }
FOOTER=$(jq -r '.footer // ""' "$ROOT/config.json"); LEDGER=$ROOT/ledger.jsonl
AUTO_MODE=$(jq -r '.auto_approve.mode // "off"' "$ROOT/config.json"); RET=$(jq -r '.submitted_retention_days // 14' "$ROOT/config.json")
AUTOC_MODE=$(jq -r '.auto_comment.mode // "off"' "$ROOT/config.json")
# approve_on_clean is `off | shadow | live`; an install that wrote an object reads its `.mode` (null/false read as off,
# like an absent key). Checked only on the --auto-comment path, the one that reads it (#776).
APPROVE_CLEAN=$(jq -r '.auto_comment.approve_on_clean // "off" | if type=="object" then (.mode // "off") else . end | if type=="string" then . else tojson end' "$ROOT/config.json")
# the clean_pending retry window, hours (a positive number; anything else reads as the 6 h default)
PEND_H=$(jq -r '.auto_comment.approve_pending_hours | if type=="number" and . > 0 then . else 6 end' "$ROOT/config.json")
# max_sentence_words: the preview's sentence-length warning (unset: no check; a bad value: one warning there, no refusal, no exit change)
MAXW=$(jq -r 'if (has("max_sentence_words") and .max_sentence_words != null) | not then "unset" else .max_sentence_words as $v | if ($v | type) == "number" and $v >= 1 and $v == ($v | floor) then ($v | floor | tostring) else "bad" end end' "$ROOT/config.json" 2>/dev/null) || MAXW="unset"
TRIVIAL=$(dirname "$0")/trivial-check.py
mkdir -p "$ROOT/.submitted"; find "$ROOT/.submitted" -mindepth 1 -maxdepth 1 -type d -mtime +"$RET" -exec rm -rf {} + 2>/dev/null
usage(){ echo "usage: submit-review.sh preview|submit|post --repo O/R --pr N --head SHA --request FILE [--confirm DIGEST] [--auto] [--auto-comment [--triage FILE]] [--list-waits \"S1 S2 S3\"]" >&2; exit 2; }
cmd=${1:-}; shift || usage; repo=""; pr=""; head=""; req=""; triage=""; confirm=""; list_waits="2 4 8"; auto=${PR_REVIEW_AUTO:-0}; autoc=${PR_REVIEW_AUTO_COMMENT:-0}
while [ $# -gt 0 ]; do case $1 in
  --repo) repo=$2; shift 2;; --pr) pr=$2; shift 2;; --head) head=$2; shift 2;; --request) req=$2; shift 2;; --confirm) confirm=$2; shift 2;; --auto) auto=1; shift;; --auto-comment) autoc=1; shift;; --triage) triage=$2; shift 2;; --list-waits) [ $# -ge 2 ] || usage; list_waits=$2; shift 2;; *) usage;; esac; done
[ "$auto" = 1 ] && [ "$autoc" = 1 ] && { echo "error: --auto and --auto-comment are mutually exclusive" >&2; exit 2; }
[ "$cmd" = preview ] || [ "$cmd" = submit ] || [ "$cmd" = post ] || usage
# post = preview + submit in one run, the gate read once (DW-5 of #783): only an unattended path (no person reads a preview there)
if [ "$cmd" = post ]; then
  [ "$auto" = 1 ] || [ "$autoc" = 1 ] || { echo "error: post is for --auto or --auto-comment only; a person previews, then submits with --confirm" >&2; exit 2; }
  [ -z "$confirm" ] || { echo "error: post computes its own digest; --confirm is for submit" >&2; exit 2; }
fi
[ -n "$repo" ] && [ -n "$pr" ] && [ -n "$head" ] && [ -f "$req" ] || usage
LIST_WAITS=$list_waits
for w in $LIST_WAITS; do [[ "$w" =~ ^[0-9]+$ ]] || { echo "error: --list-waits must be non-negative integers (seconds) separated by spaces, got '$LIST_WAITS'" >&2; exit 2; }; done
[ -n "${LIST_WAITS//[[:space:]]/}" ] || { echo "error: --list-waits is empty; give at least one wait in seconds" >&2; exit 2; }
[[ "$head" =~ ^[0-9a-f]{40}$ ]] || { echo "error: --head must be the full 40-char sha" >&2; exit 2; }
[[ "$pr" =~ ^[0-9]+$ ]] || { echo "error: --pr must be a PR number" >&2; exit 2; }

# 1. validate shape
jq -e 'type=="object" and (.event|IN("COMMENT","APPROVE","REQUEST_CHANGES")) and (.body|type=="string") and (.comments|type=="array")
  and all(.comments[]; (.path|type=="string") and (.line|type=="number") and (.body|type=="string" and length>0))' "$req" >/dev/null \
  || { echo "error: request shape invalid (event/body/comments[{path,line,side,body}])" >&2; exit 2; }
# 1'. closed shapes: every value the preview prints is from a closed set or escaped, every key is one the preview shows,
# so two different accepted requests never share a preview (but the two orders of one cross-side range, which the payload below puts in hunk order, share one). side and start_side: LEFT or RIGHT (null = absent); line and
# start_line: positive integers, start_line not after line on the same side (the one order rule; a cross-side range is put in hunk order by the payload below, when the file's patch is known); start_side without start_line is refused (the payload would drop
# it silently); a key outside event/body/comments (top level) or path/line/side/start_line/start_side/body (comment) is refused,
# never passed through silently. One error line, exit 2.
shape_err=$(jq -r 'def pos: type=="number" and . == floor and . > 0; def sd: . == null or . == "LEFT" or . == "RIGHT";
  [ ((keys - ["event","body","comments"])[] | "request key \(.) is not one the preview shows (event, body, comments)"),
    (.comments | to_entries[] | (.key + 1) as $n | .value as $c
      | (($c | keys - ["path","line","side","start_line","start_side","body"])[] | "comment \($n): key \(.) is not one the preview shows (path, line, side, start_line, start_side, body)")),
    (.comments | to_entries[] | (.key + 1) as $n | .value as $c
      | (if ($c.line | pos) then empty else "comment \($n): line must be a positive integer" end),
        (if ($c.side | sd) then empty else "comment \($n): side must be LEFT or RIGHT" end),
        (if ($c.start_side | sd) then empty else "comment \($n): start_side must be LEFT or RIGHT" end),
        (if $c.start_line == null then (if $c.start_side != null then "comment \($n): start_side without start_line" else empty end)
         elif ($c.start_line | pos) | not then "comment \($n): start_line must be a positive integer"
         elif ($c.line | pos) and ($c.start_side // "RIGHT") == ($c.side // "RIGHT") and $c.start_line > $c.line then "comment \($n): start_line \($c.start_line) is after line \($c.line) on the same side"
         else empty end)) ] | join("; ")' "$req" 2>/dev/null) || shape_err="request shape could not be read"
shape_err=$(printf '%s' "$shape_err" | tr -d '\000-\037\177')
[ -z "$shape_err" ] || { echo "error: request shape invalid: $shape_err" >&2; exit 2; }
body_empty_comment "$req" "$(jq -r '.event' "$req")" || exit 2
# 1a. body rule (review-writing.md § Body): "Checked and fine" is never posted, on any path
body_checked_fine "$req" || exit 2
# 1a'. body limits (review-writing.md § Body, #777 item 11): a body over 300 characters beside inline comments, or a
# "Not checked" next to a CI phrase (ci, tests, pipeline, lint, e2e, workflow, required checks, ci build, the build is red/pending/failing; the same
# line or the next one). preview warns; --auto-comment refuses.
bodywarn=$(body_warn "$req")
if [ -n "$bodywarn" ] && [ "$autoc" = 1 ]; then echo "error: --auto-comment refuses the request: $bodywarn — review-writing.md § Body" >&2; exit 2; fi
# 1b. outbound lint (context-db/bin/outbound_lint.py, the one lint every posting path calls) — before any gh read:
# local paths, secret shapes, attribution lines and bare tracker keys (tracker.kind / key_regex / url_template; a
# GitHub tracker is exempt) in the body and each inline comment, and the config footer once, before it is appended.
items=$(jq -c --arg f "$FOOTER" '[{label: "body", text: .body}] + [.comments | to_entries[] | {label: "comments[\(.key)]", text: .value.body}]
  + (if $f == "" then [] else [{label: "config footer", text: $f}] end)' "$req")
# The lint's one exemption (outbound_lint.py's module doc is the rule): a file the PR itself changes under .claude/,
# .context/ or .worktrees/. Asked for only when the plain lint refused on local-path hits alone, so a request with no
# such hit never reads the bundle. The bundle's files.json (beside --request) is a hint for this first pass: it is
# taken only when neither it nor manifest.json is a symlink and manifest.json is one JSON document naming this repo,
# PR and --head. Every path the lint exempts is then checked against GitHub's live file list below, before any post.
lerr=$(mktemp); exempt_paths=""
run_lint(){ printf '%s' "$items" | python3 "$KIT/context-db/bin/outbound_lint.py" - --surface review --items "$@" 2>"$lerr"; }
lout=$(run_lint); lrc=$?
if [ $lrc -eq 2 ] && [ -n "$lout" ] && [ ! -s "$lerr" ] && ! grep -qv '^block local-path ' <<<"$lout"; then
  rdir=$(dirname "$req")
  if [ -f "$rdir/files.json" ] && [ ! -L "$rdir/files.json" ] && [ -f "$rdir/manifest.json" ] && [ ! -L "$rdir/manifest.json" ] \
     && jq -se --arg r "$repo" --arg n "$pr" --arg h "$head" 'length == 1 and (.[0] | type == "object" and .repo == $r and (.pr|tostring) == $n and .head == $h)' "$rdir/manifest.json" >/dev/null 2>&1; then
    lout=$(run_lint --pr-files "$rdir/files.json"); lrc=$?
    [ $lrc -ne 0 ] || exempt_paths=$(sed -n 's/^exempt local-path [^:]*: //p' <<<"$lout")
  elif [ -e "$rdir/files.json" ] || [ -L "$rdir/files.json" ] || [ -e "$rdir/manifest.json" ] || [ -L "$rdir/manifest.json" ]; then
    echo "note: no changed path is exempt from the lint: the bundle beside the request is not this PR's at ${head:0:9} (files.json or manifest.json missing or a symlink, or manifest.json is not one document naming this repo, PR and head)" >&2
  fi
fi
# every hit but an `exempt` one is a block on this surface: only exit 0 with an empty stderr passes. Exit 2 with hit
# lines and an empty stderr is a refusal; anything else (stderr text, exit 3, Python's own exit 2 with no hit line)
# did not check. An exempt line is printed as a note: the payload goes out as the preview shows it, path included.
if [ $lrc -eq 0 ] && [ ! -s "$lerr" ]; then
  [ -z "$lout" ] || { echo "note: the outbound lint let these through as files this PR changes (checked against GitHub's file list before anything posts):"; printf '%s\n' "$lout"; } >&2
elif [ $lrc -eq 2 ] && [ -n "$lout" ] && [ ! -s "$lerr" ]; then
  { echo "error: the outbound lint refused the request (one line per hit: class, rule, item, line, matched text; a secret by its kind only) — link the PR/ticket or inline the evidence instead, and drop any secret or attribution line:"
    printf '%s\n' "$lout"; } >&2; rm -f "$lerr"; exit 2
else echo "error: the outbound lint did not check the request (exit $lrc): $(cat "$lerr")" >&2; rm -f "$lerr"; exit 2
fi
rm -f "$lerr"
# coverage_why DIR RULES: fills why[] when the bundle in DIR cannot back an unattended APPROVE. Read from the local bundle
# only, no gh call. The bundle is this PR's at --head: bundle.json one JSON document, no symlink, its manifest naming this
# repo, PR and head. Refused: no coverage record, files_complete not true, a coverage.unreadable path, an unreadable entry
# that is not an object with a non-empty string path (fail closed). rules=1 (the approve_on_clean gate) also needs sheet.json's settled_unreadable list (absent: refused) and lets an unreadable path
# through when the list names it; it refuses a repo-rules/ row in skipped.tsv other than `absent`, and a touched root
# CLAUDE.md or AGENTS.md (not added) with no base/ copy.
coverage_why(){
  local dir=$1 rules=$2 bj v unr st sk
  bj="$dir/bundle.json"
  if [ ! -f "$bj" ] || [ -L "$bj" ]; then why+=("no bundle.json beside the request (the bundle's coverage record)"); return; fi
  if ! jq -se --arg r "$repo" --arg n "$pr" --arg h "$head" 'length == 1 and (.[0] | type == "object" and .manifest.repo == $r and (.manifest.pr|tostring) == $n and .manifest.head == $h)' "$bj" >/dev/null 2>&1; then
    why+=("bundle.json is not this PR's bundle at ${head:0:9}"); return; fi
  v=$(jq -r '.coverage | if type != "object" then "missing" elif .files_complete != true then "incomplete" elif (.unreadable|type) != "array" then "unknown" else "ok" end' "$bj")
  case $v in
    missing) why+=("bundle.json has no coverage record (an older fetch-context.sh)"); return ;;
    incomplete) why+=("coverage.files_complete is not true ($(jq -r '.coverage.unlisted // "?"' "$bj") changed files not listed)") ;;
    unknown) why+=("coverage.unreadable is not a list") ;;
  esac
  # an entry the gate cannot name a path for (a bare string, no path, an empty one) is not read as "nothing unreadable"
  v=$(jq -r '[.coverage.unreadable[]? | select(type != "object" or (.path | type) != "string" or .path == "")] | length' "$bj" 2>/dev/null) || v=1
  [ "$v" = 0 ] || why+=("coverage.unreadable has $v entr$( [ "$v" = 1 ] && echo y || echo ies) that name no path (each must be {path, reason})")
  unr=$(jq -r '[.coverage.unreadable[]? | objects | .path | strings | select(. != "")] | unique | .[]' "$bj")
  if [ "$rules" = 1 ]; then  # the list is required even when nothing is unreadable: an older runner's sheet fails closed
    st="$dir/sheet.json"
    if ! jq -e '.settled_unreadable | type == "array" and all(.[]; type == "string")' "$st" >/dev/null 2>&1; then
      why+=("sheet.json has no settled_unreadable list (an older runner's sheet): rerun the runner")
    elif [ -n "$unr" ]; then unr=$(jq -rn --slurpfile s "$st" --arg u "$unr" '$u | split("\n") | map(select(. != "" and (IN($s[0].settled_unreadable[]) | not))) | .[]'); fi
  fi
  [ -z "$unr" ] || why+=("unreadable file(s) no one read: $(paste -s -d, - <<<"$unr" | sed 's/,/, /g')")
  [ "$rules" = 1 ] || return 0
  sk="$dir/skipped.tsv"
  if [ ! -f "$sk" ] || [ -L "$sk" ]; then why+=("no skipped.tsv in the bundle (the rule-file rows)"); return; fi
  v=$(awk -F'\t' '$1 ~ /^repo-rules\// && $2 !~ /^absent/ {printf "%s%s (%s)", sep, $1, $2; sep=", "}' "$sk")
  [ -z "$v" ] || why+=("rule file(s) not read: $v")
  v=$(jq -r '[.files[]? | select(.status != "added" and ((.filename | IN("CLAUDE.md","AGENTS.md")) or ((.previous_filename // "") | IN("CLAUDE.md","AGENTS.md")))) | .base] | unique | .[]' "$bj" \
    | while IFS= read -r b; do [ -f "$dir/$b" ] && [ ! -L "$dir/$b" ] || printf '%s\n' "$b"; done)
  [ -z "$v" ] || why+=("touched rule file(s) with no baseline copy: $(paste -s -d, - <<<"$v" | sed 's/,/, /g')")
}
[ "$auto" = 1 ] && { [ "$(jq -r .event "$req")" = "APPROVE" ] || { echo "error: --auto is only for APPROVE" >&2; exit 2; }; }
# an unattended APPROVE is a scope line only (review-writing.md § Body; agents/auto-runner.md): a body of at most 3 lines
# and 300 characters, no attribution wording (auto-approved, AI-generated, by a bot; the user owns the approval), and under
# --auto no inline comment (the approve_on_clean gate refuses those itself, exit 8). One check for --auto and for an
# --auto-comment APPROVE (the body rule of #777).
if [ "$auto" = 1 ] || { [ "$autoc" = 1 ] && [ "$(jq -r .event "$req")" = "APPROVE" ]; }; then
  body_approve_rules "$req" "$auto" || exit 2
fi
if [ "$auto" = 1 ]; then
  [ "$AUTO_MODE" = live ] || { echo "error: auto_approve.mode is '$AUTO_MODE', not 'live' — refusing to auto-approve (shadow mode reports only)" >&2; exit 8; }
  # coverage (#783): the bundle beside the request must show every touched file, the auto-runner's three fallback cases
  why=(); coverage_why "$(dirname "$req")" 0
  [ ${#why[@]} -eq 0 ] || { echo "error: --auto refuses the APPROVE on ${head:0:9}: $(printf '%s; ' ${why[@]+"${why[@]}"} | sed 's/; $//')" >&2; exit 8; }
fi
approve_clean=0; shadow_eval=0
if [ "$autoc" = 1 ]; then
  # unattended auto-COMMENT path (owner-decision scope, issue-tracked): opt-in config. COMMENT, or APPROVE
  # on a clean runner sheet under auto_comment.approve_on_clean — never REQUEST_CHANGES here, whatever the
  # request says.
  case "$(jq -r .event "$req")" in
    COMMENT) [ -z "$triage" ] || shadow_eval=1 ;;
    APPROVE) approve_clean=1 ;;
    *) echo "error: --auto-comment is only for COMMENT (or APPROVE on a clean sheet under auto_comment.approve_on_clean); never REQUEST_CHANGES on this path" >&2; exit 2 ;;
  esac
  [ "$AUTOC_MODE" = live ] || { echo "error: auto_comment.mode is '$AUTOC_MODE', not 'live' — refusing to auto-comment (shadow mode reports only)" >&2; exit 8; }
  if [ "$approve_clean" = 1 ] || [ "$shadow_eval" = 1 ]; then  # the only paths that read the key
    case "$APPROVE_CLEAN" in off|shadow|live) ;; *) echo "config error: auto_comment.approve_on_clean is '$APPROVE_CLEAN' in $ROOT/config.json — it must be off, shadow or live (a string, or an object whose .mode is one); this is a bad config value, not a usage error" >&2; exit 2;; esac
  fi
  if [ "$approve_clean" = 1 ] && [ "$APPROVE_CLEAN" != live ]; then
    echo "error: auto_comment.approve_on_clean is '$APPROVE_CLEAN', not 'live' — refusing to auto-approve a clean sheet (shadow posts the COMMENT with --triage and only ledgers the would-approve)" >&2; exit 8
  fi
  if [ "$shadow_eval" = 1 ] && [ "$APPROVE_CLEAN" != shadow ]; then
    echo "error: --triage on a COMMENT is the approve_on_clean shadow evaluation, and approve_on_clean is '$APPROVE_CLEAN', not 'shadow'" >&2; exit 2
  fi
  if [ "$approve_clean" = 1 ] || [ "$shadow_eval" = 1 ]; then
    [ -n "$triage" ] && [ -f "$triage" ] || { echo "error: an APPROVE under --auto-comment needs --triage FILE (the runner's triage.json, sheet.json + traps.json beside it) to prove the sheet is clean" >&2; exit 2; }
  fi
fi
[ "$approve_clean" = 1 ] || [ "$shadow_eval" = 1 ] || [ -z "$triage" ] || { echo "error: --triage only applies under --auto-comment (an APPROVE, or the approve_on_clean shadow COMMENT)" >&2; exit 2; }

# 2. live PR state
live=$(gh api "repos/$repo/pulls/$pr" 2>/dev/null) && jq -e '.head.sha|type=="string"' >/dev/null 2>&1 <<<"$live" \
  || { echo "error: cannot read repos/$repo/pulls/$pr (a GitHub read failed; nothing posted, retry later)" >&2; exit 10; }
live_head=$(jq -r .head.sha <<<"$live"); base=$(jq -r .base.sha <<<"$live"); state=$(jq -r .state <<<"$live")
if [ "$autoc" = 1 ]; then
  pr_author=$(jq -r .user.login <<<"$live")
  if [ "$pr_author" = "$ME" ]; then
    # Default: never on the user's own PR (pr-scan excludes them). Opt-in: the user asked for their own PRs to get
    # the same unattended COMMENT (e.g. a lane that watches every PR of an epic) — set PR_REVIEW_ALLOW_OWN=1 for that
    # session only. GitHub accepts a COMMENT review from the author; APPROVE/REQUEST_CHANGES on an own PR stay refused.
    [ "${PR_REVIEW_ALLOW_OWN:-0}" = "1" ] || { echo "error: --auto-comment refuses to post on the user's own PR (set PR_REVIEW_ALLOW_OWN=1 only when the user asked for reviews of their own PRs)" >&2; exit 8; }
    [ "$(jq -r '.event' "$req")" = "COMMENT" ] || { echo "error: PR_REVIEW_ALLOW_OWN permits COMMENT only on the user's own PR" >&2; exit 8; }
    echo "note: own PR; posting under PR_REVIEW_ALLOW_OWN=1" >&2
  fi
fi
if [ "$state" != "open" ]; then
  # A merged/closed PR still accepts reviews (post-merge findings keep their inline anchors); allow only on explicit opt-in.
  [ "${PR_REVIEW_ALLOW_CLOSED:-0}" = "1" ] || { echo "error: PR is $state (set PR_REVIEW_ALLOW_CLOSED=1 to post a post-merge review; never APPROVE/REQUEST_CHANGES on a merged PR)" >&2; exit 3; }
  [ "$(jq -r '.event' "$req")" = "COMMENT" ] || { echo "error: PR is $state; only COMMENT reviews may be posted post-merge" >&2; exit 3; }
  echo "note: PR is $state; posting a post-merge COMMENT review" >&2
fi
[ "$live_head" = "$head" ] || { echo "error: head moved $head -> $live_head; re-run fetch-context and re-review the delta" >&2; exit 3; }
if [ "$auto" = 1 ]; then
  gate=$(python3 "$TRIVIAL" "$repo" "$pr" --head "$head" 2>&1) || { echo "error: trivial-check failed: $(jq -r '.reasons|join("; ")' <<<"$gate" 2>/dev/null || echo "$gate" | tail -c 300)" >&2; exit 8; }
  [ "$(jq -r '.eligible // false' <<<"$gate")" = true ] || { echo "error: trivial-check says NOT eligible on $head: $(jq -r '.reasons|join("; ")' <<<"$gate")" >&2; exit 8; }
  echo "note: --auto gate passed (class $(jq -r .class <<<"$gate"))" >&2
fi
clean_gate(){ # fills why[] (refusals) and snote[] (shadow-only notes) for the clean-sheet gate on $head
  local dir sheet traps v nu br prot rules perr prc protected base_ref ms draft required dismiss need_appr approvals
  local crs sts ncr nst badcr reqbad stbad crq th unres E='{}' A='[]'
  dir=$(dirname "$triage"); sheet="$dir/sheet.json"; traps="$dir/traps.json"
  # (a) the runner's sheet, bound to this exact head by its sidecar (a triage.json alone carries no head)
  if ! jq -e 'type=="array"' "$triage" >/dev/null 2>&1; then why+=("triage file is not a findings array")
  else v=$(jq 'length' "$triage"); [ "$v" = 0 ] || why+=("triage has $v finding(s)"); fi
  if [ ! -f "$sheet" ]; then why+=("no sheet.json beside the triage (the runner's sidecar binding it to a head)")
  elif ! jq -e 'type=="object"' "$sheet" >/dev/null 2>&1; then why+=("sheet.json is not an object")
  else
    [ "$(jq -r --arg r "$repo" --arg p "$pr" '(.repo==$r) and ((.pr|tostring)==$p)' "$sheet")" = true ] || why+=("sheet.json is for $(jq -r '"\(.repo)#\(.pr)"' "$sheet"), not $repo#$pr")
    v=$(jq -r '.head // ""' "$sheet"); [ "$v" = "$head" ] || why+=("sheet.json is for head ${v:0:9}, not ${head:0:9} (stale sheet)")
    v=$(jq -r '.recommend // ""' "$sheet"); [ "$v" = "APPROVE-if-user-agrees" ] || why+=("sheet recommends '$v', not APPROVE-if-user-agrees")
    v=$(jq -r '.needs // ""' "$sheet"); [ "$v" = nothing ] || why+=("sheet NEEDS '$v', not 'nothing'")
    # the runner writes each count as a list (names) or a number; the gate counts either, and prints the count
    v=$(jq -r '.unverified_traps | if .==null then "missing" elif type=="array" then length elif type=="number" then . else "bad" end' "$sheet"); [ "$v" = 0 ] || why+=("sheet unverified_traps is $v")
    v=$(jq -r '.demoted | if .==null then "missing" elif type=="array" then length elif type=="number" then . else "bad" end' "$sheet"); [ "$v" = 0 ] || why+=("sheet demoted is $v (lens claims turned into body questions)")
  fi
  if [ ! -f "$traps" ]; then why+=("no traps.json beside the triage")
  elif ! nu=$(jq 'if type=="array" then [.[] | select(.result=="unverified")] | length else error("not a list") end' "$traps" 2>/dev/null); then why+=("traps.json is not a trap list")
  else [ "$nu" = 0 ] || why+=("traps.json has $nu unverified trap(s)"); fi
  [ "$(jq -r '.comments|length' "$req")" = 0 ] || why+=("request carries inline comments")
  # (a') the bundle beside the triage: every touched file read, or settled by the runner; the repo's rule files read
  coverage_why "$dir" 1
  # (b) the live PR: not a draft, nothing unresolved, mergeable
  draft=$(jq -r '.draft // false' <<<"$live"); [ "$draft" = false ] || why+=("PR is a draft")
  ms=$(jq -r '.mergeable_state // "unknown"' <<<"$live"); base_ref=$(jq -r '.base.ref // ""' <<<"$live")
  th=$(gh api graphql --paginate -f query='query($o:String!,$r:String!,$n:Int!,$endCursor:String){repository(owner:$o,name:$r){pullRequest(number:$n){reviewThreads(first:100,after:$endCursor){pageInfo{hasNextPage endCursor}nodes{isResolved}}}}}' \
    -F o="${repo%/*}" -F r="${repo#*/}" -F n="$pr" 2>/dev/null) || th=""
  if ! unres=$(jq -se 'if all(.[]; .data.repository.pullRequest.reviewThreads.nodes|type=="array") then [.[].data.repository.pullRequest.reviewThreads.nodes[] | select(.isResolved|not)] | length else error("no threads") end' <<<"$th" 2>/dev/null); then
    why+=("cannot read the review threads")
  elif [ "$unres" != 0 ]; then why+=("$unres unresolved review thread(s)"); fi
  # (c) the base branch's gate: classic protection (admin read) + rulesets (read access) + the branch summary
  br=""; prot=""; rules=""
  if [ -z "$base_ref" ]; then why+=("live PR has no base ref")
  else
    br=$(gh api "repos/$repo/branches/$base_ref" 2>/dev/null) || { br=""; why+=("cannot read branch $base_ref"); }
    protected=$(jq -r '.protected // false' <<<"${br:-$E}" 2>/dev/null)
    perr=$(mktemp); prot=$(gh api "repos/$repo/branches/$base_ref/protection" 2>"$perr"); prc=$?
    if [ $prc -ne 0 ]; then
      if grep -q 'HTTP 404' "$perr" && { [ "$protected" = false ] || [ "$(jq -r '.message // ""' <<<"$prot" 2>/dev/null)" = "Branch not protected" ]; }; then prot=$E   # no classic protection (a ruleset sets .protected); the rulesets below carry the gate
      elif grep -qE 'HTTP 40[34]' "$perr"; then prot=""; why+=("branch protection on $base_ref is unreadable ($(grep -oE 'HTTP 40[34]' "$perr" | head -1)) — an unreadable gate is not a green gate")
      else prot=""; why+=("cannot read branch protection on $base_ref"); fi
    fi
    rm -f "$perr"
    rules=$(gh api --paginate "repos/$repo/rules/branches/$base_ref?per_page=100" 2>/dev/null) && rules=$(jq -sc 'add // []' <<<"$rules" 2>/dev/null) || { rules=""; why+=("cannot read the rulesets on $base_ref"); }
  fi
  required=$(jq -nc --argjson b "${br:-$E}" --argjson p "${prot:-$E}" --argjson r "${rules:-$A}" '[($b.protection.required_status_checks.contexts // [])[],
    ($p.required_status_checks.contexts // [])[], ($p.required_status_checks.checks // [])[].context,
    ($r[] | select(.type=="required_status_checks") | .parameters.required_status_checks[]?.context)] | unique')
  dismiss=$(jq -n --argjson p "${prot:-$E}" --argjson r "${rules:-$A}" '($p.required_pull_request_reviews.dismiss_stale_reviews // false)
    or any($r[]; .type=="pull_request" and (.parameters.dismiss_stale_reviews_on_push // false))')
  need_appr=$(jq -n --argjson p "${prot:-$E}" --argjson r "${rules:-$A}" '[($p.required_pull_request_reviews.required_approving_review_count // 0),
    ($r[] | select(.type=="pull_request") | .parameters.required_approving_review_count // 0)] | max')
  # (d) checks on the exact head: every required context has a completed `success`; skipped/neutral is
  #     green only for a check the base branch does not require
  cr_raw=$(gh api --paginate "repos/$repo/commits/$head/check-runs?per_page=100" 2>/dev/null) || { cr_raw=""; why+=("cannot read check-runs on head"); }
  st_raw=$(gh api "repos/$repo/commits/$head/status" 2>/dev/null) || { st_raw=""; why+=("cannot read combined status on head"); }
  crs=$(jq -sc '[.[].check_runs[]?]' <<<"${cr_raw:-$E}" 2>/dev/null) || { crs=$A; why+=("check-runs unparseable"); }
  sts=$(jq -c '[.statuses[]?]' <<<"${st_raw:-$E}" 2>/dev/null) || { sts=$A; why+=("combined status unparseable"); }
  ncr=$(jq 'length' <<<"$crs"); nst=$(jq 'length' <<<"$sts")
  if [ -n "$cr_raw" ] && [ "$ncr" = 0 ] && [ "$nst" = 0 ]; then why+=("no check-runs or statuses on head"); fi
  badcr=$(jq -r --argjson req "$required" '[.[] | select((.name as $n | $req | index($n)) | not)
    | select(.status != "completed" or ((.conclusion // "") | IN("success","skipped","neutral") | not)) | .name] | join(", ")' <<<"$crs")
  [ -z "$badcr" ] || why+=("checks not green: $badcr")
  # which of the check refusals are only "still running" (nothing red): the gate retries those next tick
  cfail=$(jq -r --argjson req "$required" '[.[] | select(.status=="completed" and ((.conclusion // "") | IN("success","skipped","neutral") | not))
    | select((.name as $n | $req | index($n)) | not) | .name] | length' <<<"$crs" 2>/dev/null) || cfail=1
  rfail=$(jq -rn --argjson req "$required" --argjson cr "$crs" --argjson st "$sts" '[$req[] as $c
    | [$cr[] | select(.name==$c)] as $runs | [$st[] | select(.context==$c)] as $ss
    | select((any($runs[]; .status=="completed" and .conclusion=="success") or any($ss[]; .state=="success")) | not)
    | select(any($runs[]; .status=="completed") or any($ss[]; .state != "pending"))] | length' 2>/dev/null) || rfail=1
  { [ "$cfail" = 0 ] && [ "$rfail" = 0 ]; } || chk_red=1
  cpend=$(jq -r '[.[] | select(.status != "completed")] | length' <<<"$crs" 2>/dev/null) || cpend=0
  rpend=$(jq -rn --argjson req "$required" --argjson cr "$crs" --argjson st "$sts" '[$req[] as $c
    | [$cr[] | select(.name==$c)] as $runs | [$st[] | select(.context==$c)] as $ss
    | select((any($runs[]; .status=="completed" and .conclusion=="success") or any($ss[]; .state=="success")) | not)
    | select((any($runs[]; .status=="completed") or any($ss[]; .state != "pending")) | not)] | length' 2>/dev/null) || rpend=0
  chk_pend=$((cpend + rpend))
  reqbad=$(jq -rn --argjson req "$required" --argjson cr "$crs" --argjson st "$sts" '[$req[] as $c
    | [$cr[] | select(.name==$c)] as $runs | [$st[] | select(.context==$c)] as $ss
    | if any($runs[]; .status=="completed" and .conclusion=="success") or any($ss[]; .state=="success") then empty
      elif ($runs|length)==0 and ($ss|length)==0 then "\($c) not reported yet"
      else "\($c) \(([$runs[] | .conclusion // .status] + [$ss[].state]) | join("/"))" end] | join(", ")')
  [ -z "$reqbad" ] || why+=("required checks not green: $reqbad")
  if [ -n "$st_raw" ]; then
    stbad=$(jq -r 'if (.total_count // 0) > 0 and .state != "success" then .state else "" end' <<<"$st_raw" 2>/dev/null) || stbad="unparseable"
    [ -z "$stbad" ] || { why+=("combined status $stbad"); if [ "$stbad" = pending ]; then chk_pend=$((chk_pend + 1)); else chk_red=1; fi; }
  fi
  # (e) reviews: no standing CHANGES_REQUESTED; the approvals count tells a `blocked` state apart
  approvals=0
  rev_raw=$(gh api --paginate "repos/$repo/pulls/$pr/reviews?per_page=100" 2>/dev/null) || { rev_raw=""; why+=("cannot read the PR reviews"); }
  if [ -n "$rev_raw" ]; then
    crq=$(jq -rs '[.[][]? | select(.state | IN("APPROVED","CHANGES_REQUESTED","DISMISSED"))] | group_by(.user.login) | map(last | select(.state=="CHANGES_REQUESTED") | .user.login) | join(", ")' <<<"$rev_raw" 2>/dev/null) || crq="unparseable"
    [ -z "$crq" ] || why+=("CHANGES_REQUESTED standing from: $crq")
    approvals=$(jq -s --arg a "$pr_author" '[.[][]? | select(.user.login != $a and (.state | IN("APPROVED","CHANGES_REQUESTED","DISMISSED")))] | group_by(.user.login) | map(last | select(.state=="APPROVED")) | length' <<<"$rev_raw" 2>/dev/null) || approvals=0
  fi
  # (f) mergeable_state: clean, or blocked only where the missing approval explains it (required approvals
  #     > approvals present; every other gate this function reads already held or refused above)
  case "$ms" in
    clean) ;;
    blocked)
      if [ "${need_appr:-0}" -gt 0 ] 2>/dev/null && [ "$approvals" -lt "$need_appr" ]; then :
      elif [ "${chk_pend:-0}" -gt 0 ] && [ "$chk_red" = 0 ]; then why+=("mergeable_state blocked while checks run")   # GitHub reports blocked while a required check runs
      else why+=("mergeable_state blocked, and not by a missing approval ($approvals of ${need_appr:-?} required present) — cannot tell what blocks it"); fi ;;
    unstable) if [ "${chk_pend:-0}" -gt 0 ] && [ "$chk_red" = 0 ]; then why+=("mergeable_state unstable while checks run"); else why+=("mergeable_state unstable with no check running (needs clean, or blocked only by the missing approval)"); fi ;;
    *) why+=("mergeable_state $ms (needs clean, or blocked only by the missing approval)") ;;
  esac
  # (g) an APPROVE must not outlive a later push: dismiss stale reviews on the base branch (classic or ruleset)
  if [ "$dismiss" != true ] && [ -n "$base_ref" ]; then
    v="dismiss stale reviews is off on $base_ref, so an APPROVE would survive later pushes — enable dismiss stale reviews on $base_ref, or keep approve_on_clean: shadow"
    if [ "$approve_clean" = 1 ]; then why+=("$v"); else snote+=("live would also refuse: $v"); fi
  fi
}
# clean_pending: the gate refused only because required/other checks are still running — never a red check, never any
# other reason. The ledger row lets the next tick run the gate again on the same head (sheet.json is bound to the head,
# so no new runner is needed); a permanent refusal falls back to a one-line COMMENT instead (the header above).
only_pending(){
  [ ${#why[@]} -gt 0 ] && [ "${chk_red:-0}" = 0 ] || return 1
  local w; for w in ${why[@]+"${why[@]}"}; do case "$w" in "checks not green: "*|"required checks not green: "*|"combined status pending"|"mergeable_state unstable while checks run"|"mergeable_state blocked while checks run") ;; *) return 1;; esac; done
}
exp_why=""
pending_expired(){ # true when the head's FIRST clean_pending row is older than PEND_H hours
  [ -f "$LEDGER" ] || return 1
  local first now; now=$(date +%s)
  first=$(jq -sr --arg r "$repo" --argjson p "$pr" --arg h "$head" '[.[] | select(.repo==$r and .pr==$p and .head==$h and .status=="clean_pending")] | first | .ts // "" | if .=="" then "" else (fromdateiso8601 | tostring) end' "$LEDGER" 2>/dev/null) || { exp_why="the ledger is unreadable, so the retry bound cannot be checked"; return 0; }  # fail toward the bound
  [ -n "$first" ] && [ $((now - first)) -gt "$(jq -nr --argjson h "$PEND_H" '$h * 3600 | floor')" ]
}
ledger_clean_pending(){ # once per head: the has-a-row check and the append share one lock
  ( flock 9
    if [ -f "$LEDGER" ]; then  # an unreadable ledger gets no row appended (the bound then fires in pending_expired)
      have=$(jq -sr --arg r "$repo" --argjson p "$pr" --arg h "$head" 'any(.[]; .repo==$r and .pr==$p and .head==$h and .status=="clean_pending")' "$LEDGER" 2>/dev/null) || exit 0
      [ "$have" = false ] || exit 0   # a clean_pending row on this head, whatever rows (surfaced, announced, kb_flush) came after it; an unreadable answer adds nothing
    fi
    jq -nc --arg repo "$repo" --argjson pr "$pr" --arg head "$head" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg why "$reasons" \
      '{repo:$repo, pr:$pr, head:$head, status:"clean_pending", ts:$ts, event:"APPROVE", reason:$why}' >> "$LEDGER" ) 9>"$ROOT/.ledger.lock"
}
shadow_verdict=""; shadow_pass=0; chk_red=0
if [ "$approve_clean" = 1 ] || [ "$shadow_eval" = 1 ]; then
  # clean-sheet gate, re-read at call time on the exact head — the main session's decision is never trusted alone
  why=(); snote=(); chk_red=0; clean_gate
  reasons=""; [ ${#why[@]} -gt 0 ] && { reasons=$(printf '%s; ' ${why[@]+"${why[@]}"}); reasons=${reasons%; }; }
  if [ "$approve_clean" = 1 ]; then
    if [ -n "$reasons" ]; then
      if only_pending; then
        if pending_expired; then reasons="${exp_why:-checks still pending after ${PEND_H}h}; $reasons"   # permanent: the one-line COMMENT
        else
          # preview writes nothing; the submit line records the row (it refuses at this same gate before the --confirm check)
          { [ "$cmd" = submit ] || [ "$cmd" = post ]; } && ledger_clean_pending
          echo "error: approve_on_clean gate refused on ${head:0:9} (clean_pending — checks still running, retried until ${PEND_H}h after the first refusal; submit records it): $reasons" >&2; exit 8
        fi
      fi
      echo "error: approve_on_clean gate refused on ${head:0:9}: $reasons" >&2; exit 8
    fi
    echo "note: approve_on_clean gate passed on ${head:0:9} (clean sheet on this head, required checks green, dismiss stale reviews on, nothing unresolved, author is not the user)" >&2
  else
    if [ -z "$reasons" ]; then shadow_pass=1; shadow_verdict="would approve (clean)"; else shadow_verdict="would refuse: $reasons"; fi
    [ ${#snote[@]} -gt 0 ] && shadow_verdict="$shadow_verdict ($(printf '%s; ' ${snote[@]+"${snote[@]}"} | sed 's/; $//'))"
    echo "note: approve_on_clean shadow on ${head:0:9}: $shadow_verdict" >&2
  fi
fi
# comment paths must be in the PR's file list
files_raw=$(gh api --paginate "repos/$repo/pulls/$pr/files?per_page=100" 2>&1) || { echo "error: cannot read the PR file list: $(printf '%s' "$files_raw" | tail -c 200)" >&2; exit 10; }
files=$(jq -sc '[add[]?.filename]' <<<"$files_raw") || { echo "error: PR file list is not JSON" >&2; exit 10; }
badpaths=$(jq -r --argjson f "$files" '[.comments[].path] | unique | map(select(. as $p | $f | index($p) | not)) | .[]' "$req")
[ -z "$badpaths" ] || { echo "error: comment path(s) not in PR diff: $badpaths" >&2; exit 2; }
# the lint's exemption rests on this live list, never on the bundle alone: every exempted path must be a filename here
if [ -n "$exempt_paths" ]; then
  unlisted=$(jq -rn --argjson f "$files" --arg e "$exempt_paths" '$e | split("\n") | map(select(. != "" and (IN($f[]) | not))) | unique | join(", ")')
  [ -z "$unlisted" ] || { echo "error: the outbound lint exempted path(s) GitHub's file list for this PR does not hold: $unlisted — the bundle's files.json is not this PR's; nothing posted" >&2; exit 2; }
fi
# each anchor (line, and start_line) must sit inside a hunk of its file's patch on its side: RIGHT in a `+c,d` range,
# LEFT in a `-a,b` range. A file the listing gives no patch for (binary, too large) cannot be checked: noted, not refused
# (GitHub's own 422 stays the backstop and posts nothing).
patchmap=$(jq -sc 'add // [] | map({key: .filename, value: .patch}) | from_entries' <<<"$files_raw") || { echo "error: PR file list is not JSON" >&2; exit 10; }
badanchors=$(anchor_errors "$patchmap" "$req")
[ -z "$badanchors" ] || { echo "error: inline anchor outside the file's patch (a line or start_line not inside a hunk on its own side of the diff, or a range whose two ends sit in different hunks; the order of a same-side range is the shape check's: GitHub would reject the whole review): $badanchors" >&2; exit 2; }
nopatch=$(jq -r --argjson pm "$patchmap" '[.comments[].path | select($pm[.] == null)] | unique | join(", ")' "$req")

# 3. canonical payload (marker appended once; footer stays "" in config; digest covers the exact bytes that will be posted)
marker="<!-- pr-review:v1 head=$head base=$base by=$ME -->"
# a range whose ends sit on different sides is ordered by its place in the hunk (GitHub refuses the whole review when the start comes after the end):
# the two ends swap when the start is later in the patch. A same-side range keeps the shape check's order; a file with no patch is left as asked.
payload=$(jq -c --argjson pm "$patchmap" --arg m "$marker" --arg f "$FOOTER" --arg h "$head" '
  def posmap($p): reduce ($p | split("\n")[]) as $l ({o: 0, l: 0, r: 0, m: {}};
      .o += 1
      | if ($l | startswith("@@")) then ($l | capture("^@@ -(?<a>\\d+)(?:,\\d+)? \\+(?<c>\\d+)")) as $h | .l = ($h.a | tonumber) | .r = ($h.c | tonumber)
        elif ($l | startswith("-")) then .m["L\(.l)"] = .o | .l += 1
        elif ($l | startswith("+")) then .m["R\(.r)"] = .o | .r += 1
        elif ($l | startswith("\\")) then .
        else .m["L\(.l)"] = .o | .m["R\(.r)"] = .o | .l += 1 | .r += 1 end) | .m;
  def inorder: if .start_line != null and ((.start_side // "RIGHT") != (.side // "RIGHT")) and ($pm[.path] != null) then
      (posmap($pm[.path])) as $m | $m["\((.start_side // "RIGHT") | .[0:1])\(.start_line)"] as $ps | $m["\((.side // "RIGHT") | .[0:1])\(.line)"] as $pe
      | if $ps != null and $pe != null and $ps > $pe then . + {line: .start_line, side: .start_side, start_line: .line, start_side: (.side // "RIGHT")} else . end
    else . end;
  .comments |= map(inorder | {path, line, side: (.side // "RIGHT"), body} + (if .start_line then {start_line, start_side: (.start_side // "RIGHT")} else {} end))
  | .body |= (rtrimstr("\n") + (if $f=="" then "" else "\n\n" + $f end) + "\n\n" + $m)
  | {commit_id: $h, event, body, comments}' "$req")
digest=$(printf '%s' "$payload" | sha256sum | cut -c1-64)

if [ "$cmd" = preview ] || [ "$cmd" = post ]; then
  echo "== review preview for $repo#$pr @ ${head:0:9} (base ${base:0:9})"
  # body rule (review-writing.md § Body): the body is empty or one line when inline comments carry the findings
  [ -z "$bodywarn" ] || echo "warning: $bodywarn — review-writing.md § Body" >&2
  echo "event: $(jq -r .event <<<"$payload") · inline comments: $(jq '.comments|length' <<<"$payload")"
  [ -z "$nopatch" ] || echo "note: anchors not checked, the file list gives no patch for: $nopatch" >&2
  # every comment in full: this is the text GitHub receives (a 350+ character one also warns, review-writing.md § Body).
  # Text is always printed indented six spaces, so a typed line never sits at column 0. A text holding a control character
  # (any of U+0000-U+0009, U+000B-U+001F, U+007F; line feed only breaks lines) is shown JSON-escaped line by line (backslash
  # as \\, TAB \t, CR \r, BS \b, FF \f, every other one \u00XX): the encoding is injective, two texts never share a preview.
  # A "!! " note at column 0, a prefix the script prints for nothing else, sits directly above each such field (path, comment, body: "!! <field> shown JSON-escaped") and once at the end; every field is marked on its own.
  # Only the display is encoded: the payload and the digest are as requested.
  vis='def ctl: "[\u0000-\u0009\u000b-\u001f\u007f]"; def cnt: [match(ctl; "g")] | length;
    def hx: "0123456789abcdef"[.:.+1];
    def enc($nl): explode | map(if . == 92 then "\\\\" elif . == 9 then "\\t" elif . == 13 then "\\r" elif . == 8 then "\\b"
      elif . == 12 then "\\f" elif . == 10 and $nl then "\\n" elif (. < 32 and . != 10) or . == 127 then "\\u00" + (./16|floor|hx) + (.%16|hx)
      else [.] | implode end) | join("");
    def lines: if test(ctl) then split("\n") | map(enc(false)) else split("\n") end;
    def pvis: if test("[\u0000-\u001f\u007f]") then enc(true) else . end;
    def pcnt: [match("[\u0000-\u001f\u007f]"; "g")] | length;
    def mark($f; $n): if $n > 0 then "!! \($f) shown JSON-escaped (\($n) control characters):" else empty end;'
  jq -r "$vis"'
    .comments[] | mark("path"; .path|pcnt),
      "  - \(.path|pvis):\(if .start_line then "\(.start_line)[\(.start_side // "RIGHT")]-" else "" end)\(.line) [\(.side)]",
      mark("comment"; .body|cnt), (.body | lines[] | "      " + .)' <<<"$payload"
  jq -r '.comments | to_entries[] | select((.value.body | length) > 350) | "warning: inline comment \(.key + 1) (\(.value.path):\(.value.line)) is \(.value.body | length) characters (soft cap about 350) — review-writing.md § Body"' <<<"$payload" >&2
  # voice: config.json max_sentence_words set -> one stderr line when a sentence of the body or an inline comment is longer. Prose only (fenced and
  # inline code and table rows are skipped; a word is any token with a letter or digit of any script); a warning, never a refusal: stdout, the digest and every exit code are as without it. A value that is no whole number >= 1 is
  # one warning and no check. Unset: nothing printed.
  if [ "$MAXW" != unset ]; then
    case $MAXW in
      bad) echo "warning: voice: max_sentence_words in $ROOT/config.json is a bad value and ignored (a whole number, 1 or more, a JSON number): sentence length not checked" >&2;;
      *) jq -r --argjson max "$MAXW" 'def prose: gsub("(?s)```.*?```"; " ") | gsub("(?s)```.*$"; " ") | gsub("`[^`]*`"; " ") | gsub("(^|\\n)[ \\t]*\\|[^\\n]*"; "\n");
          def longs: prose | [split("(?<=[.!?])\\s+|\\n[ \\t]*\\n|\\n[ \\t]*([-*]|[0-9]+\\.)[ \\t]+"; null)[] | [splits("\\s+") | select(test("[[:alnum:]]"))] | select(length > $max)] | length;
          [(.body | longs) as $n | select($n > 0) | {w: "body", n: $n}] + [.comments | to_entries[] | (.value.body | longs) as $n | select($n > 0) | {w: "comment \(.key + 1) (\(.value.path):\(.value.line))", n: $n}]
          | if length == 0 then empty else "warning: voice: \(map(.n) | add) sentence(s) over \($max) words (\(map(.w) | join(", ")))" end' "$req" >&2 || echo "warning: voice: sentence length could not be checked" >&2;;
    esac
  fi
  echo "-- body --"; jq -r "$vis"'mark("body"; .body|cnt), (.body | lines[] | "      " + .)' <<<"$payload"; echo "-- end body --"
  escaped=$(jq -r "$vis"'([.comments[] | .path|pcnt] | add // 0) as $p | ([.comments[] | .body|cnt] | add // 0) as $c | (.body|cnt) as $b
    | if $p + $c + $b > 0 then "!! shown JSON-escaped in this preview: \($p + $c + $b) control characters (\($p) in paths, \($c) in inline comments, \($b) in the body); the posted text and the digest are unchanged" else empty end' <<<"$payload")
  [ -z "$escaped" ] || echo "$escaped"
  echo "digest: $digest"
  [ "$shadow_eval" = 1 ] && echo "note: approve_on_clean is shadow — submit posts this COMMENT, then ledgers the gate's verdict: $shadow_verdict"
  [ "$cmd" = post ] && confirm=$digest   # post: the digest just printed is the one submitted, in this run, on the gate above
  [ "$cmd" = post ] || { echo "submit with: submit-review.sh submit --repo $repo --pr $pr --head $head --request $req --confirm $digest"; exit 0; }
fi

# 4. submit
[ "$confirm" = "$digest" ] || { echo "error: --confirm does not match current digest $digest (request or head changed since preview)" >&2; exit 4; }
if [ "$approve_clean" = 1 ] || [ "$cmd" = post ]; then
  # narrow the gate→POST race: re-read the head right before the POST (the payload pins commit_id to it too). Every
  # `post` run does it (COMMENT, --auto APPROVE, clean APPROVE): one run has no second process whose start re-reads it
  now_head=$(gh api "repos/$repo/pulls/$pr" 2>/dev/null | jq -er '.head.sha | strings' 2>/dev/null) \
    || { echo "error: cannot re-read the head of $repo#$pr before the POST; nothing posted" >&2; exit 10; }
  [ "$now_head" = "$head" ] || { echo "error: head moved ${head:0:9} -> ${now_head:0:9} between the gate and the POST; nothing posted" >&2; exit 3; }
fi
lock="$ROOT/.submitted/$digest"; mkdir -p "$ROOT/.submitted"
# our review ids on this head BEFORE the POST: a review that appears after a failed POST is ours only when its id is new
list_mine(){ gh api --paginate "repos/$repo/pulls/$pr/reviews?per_page=100" 2>/dev/null | jq -sc --arg me "$ME" --arg h "$head" 'add // [] | map(select(.user.login==$me and .commit_id==$h))'; }
[ -d "$lock" ] || pre=$(list_mine) || { echo "error: cannot list the reviews on $repo#$pr before the POST; nothing posted" >&2; exit 10; }
pre_ids=$(jq -c 'map(.id)' <<<"${pre:-[]}")
# two gates, both must hold. `mkdir "$lock"` refuses a digest dir that already exists — an earlier
# submit of this review, whether or not it left a `claimed` file. It is not a safe exclusivity check on
# every host, though: two concurrent submits can both get a yes. So the holder is whoever also creates
# $lock/claimed with the shell's own exclusive create (claim_owner, portable.sh).
if ! { mkdir "$lock" 2>/dev/null && claim_owner "$lock/claimed"; }; then
  prev=$(jq -r '.id // empty' "$lock/response.json" 2>/dev/null)
  echo "error: this exact review was already submitted (lock $lock${prev:+, review $prev}). A second submit never POSTs; inspect GitHub, and see the header for exit 7." >&2; exit 5
fi
APPEND="$(dirname "$0")/ledger-append.sh"   # the one ledger writer (its header: exits 0 appended, 1 bad row, 2 usage, 3 lock busy, 4 write failed)
ev=$(jq -r .event <<<"$payload"); want=$(jq '.comments|length' <<<"$payload")
row(){ # row STATUS [jq args...] EXTRA-FILTER — one ledger row as compact JSON on stdout (repo, pr and head always set)
  local st=$1; shift
  jq -nc --arg repo "$repo" --argjson pr "$pr" --arg head "$head" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg st "$st" --arg ev "$ev" "$@"
}
append(){ # append ROWS — through ledger-append.sh; on a refusal prints why and the rows, returns its exit code
  local out arc
  out=$(printf '%s\n' "$1" | bash "$APPEND" "$LEDGER" 2>&1); arc=$?
  [ $arc -eq 0 ] && return 0
  echo "ledger-append.sh exit $arc: $out" >&2
  echo "the row(s) not written, to append with ledger-append.sh once the ledger is writable:"; printf '%s\n' "$1"
  return $arc
}
resp=$(printf '%s' "$payload" | gh api -X POST "repos/$repo/pulls/$pr/reviews" --input - 2>"$lock/stderr") ; rc=$?
printf '%s' "$resp" > "$lock/response.json"
if [ $rc -ne 0 ] || ! jq -e '.id' <<<"$resp" >/dev/null 2>&1; then
  echo "status: failed (rc=$rc)"; sed -n 1,20p "$lock/stderr"; jq -r '.message? // empty, (.errors[]? | tostring)' <<<"$resp" 2>/dev/null
  # a clear rejection (an HTTP 4xx answer other than 408) stored nothing: free the lock so a corrected request can be submitted,
  # and leave a `post_failed` row (rc + the first 200 characters of the error) so failures can be counted and pr-scan holds the head.
  # 401, 429 and a 403 naming a rate limit may lift by themselves: the row says "transient": true and the exit is 10 (retry)
  if [ $rc -ne 0 ] && grep -qE 'HTTP 4(0[0-79]|[1-9][0-9])' "$lock/stderr"; then
    errtext=$( { cat "$lock/stderr"; jq -r '.message? // empty' <<<"$resp" 2>/dev/null; } )
    err=$(printf '%s' "$errtext" | jq -Rs 'gsub("\\s+"; " ") | ltrimstr(" ") | .[:200]')
    transient=false
    if grep -qE 'HTTP (401|429)' "$lock/stderr" || { grep -qE 'HTTP 403' "$lock/stderr" && grep -qiE 'rate[ -]?limit' <<<"$errtext"; }; then transient=true; fi
    rm -rf "$lock"
    if ! append "$(row post_failed --argjson rc "$rc" --argjson err "$err" --arg d "$digest" --argjson tr "$transient" '{repo:$repo, pr:$pr, head:$head, status:$st, ts:$ts, event:$ev, rc:$rc, error:$err, digest:$d} + (if $tr then {transient:true} else {} end)')"; then
      echo "warning: the POST was refused and the post_failed ledger row above was not written; append it with ledger-append.sh, or the next tick tries this head again" >&2
    fi
    if [ "$transient" = true ]; then
      echo "status: failed, transient — GitHub may lift this refusal by itself; nothing posted, the lock is free. Retry on a later tick, never in this one (the header, exit 10)"; exit 10
    fi
    exit 6
  fi
  # anything else (timeout, network, 5xx, unknown) is not proof that nothing landed, and the list lags a stored review: read it again
  mine=null
  for w in $LIST_WAITS; do
    sleep "$w"
    now=$(list_mine) || continue
    mine=$(jq -c --argjson pre "$pre_ids" --argjson p "$payload" 'def norm: gsub("\r";"") | sub("\\s+$";"");
      map(select((.id as $i | $pre | index($i) | not) and ((.body // "") | norm) == ($p.body | norm))) | first // null' <<<"$now") || mine=null
    [ "$mine" != null ] && break
  done
  if [ "$mine" = null ]; then
    if ! append "$(row uncertain '{repo:$repo, pr:$pr, head:$head, status:$st, ts:$ts, review_id:null, event:$ev, comments:0}')"; then
      echo "status: uncertain, ledger write failed — the POST may have landed and the uncertain row is not in the ledger; the lock stays at $lock. Hold every unattended post and check GitHub first (the header, exit 11)"; exit 11
    fi
    echo "status: uncertain — the POST failed without a clear rejection and no new review of ours with this body is listed; the lock stays at $lock. Do not submit this digest again: the header says how it is settled"; exit 7
  fi
  echo "note: the POST reported a failure but review $(jq -r .id <<<"$mine") is on GitHub with this body; keeping the lock"
  resp=$mine; printf '%s' "$resp" > "$lock/response.json"
fi
rid=$(jq -r .id <<<"$resp")
# 5. the posted row first (a POST answered with a review id landed), then verify on GitHub
lstatus=reviewed; [ "$auto" = 1 ] && lstatus=auto_approved; [ "$autoc" = 1 ] && lstatus=auto_commented; [ "$approve_clean" = 1 ] && lstatus=auto_approved_clean
rows=$(row "$lstatus" --argjson id "$rid" --argjson n "$want" '{repo:$repo, pr:$pr, head:$head, status:$st, ts:$ts, review_id:$id, event:$ev, comments:$n}')
# shadow approve_on_clean: the gate's verdict rides beside the COMMENT just posted (never instead of it), in the same append
if [ "$shadow_eval" = 1 ]; then
  sst=shadow_approve_refused; [ "$shadow_pass" = 1 ] && sst=shadow_approve_clean
  rows+=$'\n'$(row "$sst" --argjson id "$rid" --arg why "$shadow_verdict" '{repo:$repo, pr:$pr, head:$head, status:$st, ts:$ts, comment_review_id:$id, event:"APPROVE", reason:$why}')
fi
if ! append "$rows"; then
  echo "status: posted, ledger write failed — review $rid is on GitHub, its ledger row is not; the lock stays at $lock. Never submit it again (the header, exit 9)"
  [ "$shadow_eval" = 1 ] && echo "shadow: $shadow_verdict"
  exit 9
fi
sleep 2
ver=$(gh api --paginate "repos/$repo/pulls/$pr/reviews?per_page=100" 2>/dev/null | jq -sc --argjson id "$rid" 'add // [] | map(select(.id==$id)) | first // null')
nposted=$(gh api --paginate "repos/$repo/pulls/$pr/comments?per_page=100" 2>/dev/null | jq -sc --argjson id "$rid" 'add // [] | map(select(.pull_request_review_id==$id)) | length')
if [ "$ver" = "null" ] || [ -z "$ver" ]; then
  echo "status: submitted · review $rid · inline comments $want requested"
  echo "note: review $rid not listed yet — the POST answered with its id, so it landed; its $lstatus row is in the ledger and the lock stays at $lock. Never release that lock"
  [ "$shadow_eval" = 1 ] && echo "shadow: $shadow_verdict"
  exit 0
fi
echo "status: submitted · review $rid · state $(jq -r .state <<<"$ver") · url $(jq -r .html_url <<<"$ver") · inline comments $nposted/$want"
[ "$nposted" = "$want" ] || echo "warning: inline comment count differs from request"
[ "$shadow_eval" = 1 ] && echo "shadow: $shadow_verdict"
exit 0
