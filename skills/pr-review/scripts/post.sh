#!/usr/bin/env bash
# post.sh CTX [--interactive [--confirm DIGEST]] [--list-waits "S1 S2 S3"]
# Turns one runner bundle (CTX, the dir fetch-context.sh printed) into one posted review, then writes the KB, the session
# log and the self-assessment line, and removes the bundle. The policy of the unattended path lives here, not in prose:
# reference/runner.md § `--unattended` points at this header. Every post goes through submit-review.sh (its header is the
# one home of the clean-sheet definition, the lint, the anchor and shape checks and the exit codes); nothing here loosens
# what it refuses, and every decision below rests on a file this script read itself.
#
# Reads, before any gh call (a bad one exits 2, nothing posted, one line):
#   manifest.json   one JSON document, no symlink, naming repo, pr and a 40-char head; bundle.json beside it (a complete bundle)
#   sheet.json      the runner's sheet, naming the same repo, pr and head (a sheet of another head is stale)
#   triage.json     the findings array; `decision` per finding (interactive): post | body | skip | ff (null: not walked)
#   request.draft.json  (unattended) {"body": "…", "comments": [{path, line, side, body}]}: the runner's inline comments as
#                   written and the body by review-writing.md § Body (agents/review-runner.md step 6)
#   walk.json       (interactive) {"event", "body_draft", "ff_redirects": []}: the 5c choice (reference/walk.md § 5c)
#   kb.json         optional {"bullets": ["- **<rule>** — <how>. Verified on #<pr> (<date>)."]}: one line each, at most
#                   500 characters (reference/kb-writeback.md); a bullet whose bold rule is already in the KB is skipped
# Every inline anchor is checked against the bundle's diffs/ first (`submit-review.sh anchors`): a path with no
# diffs/<path>.patch or a line outside its hunks exits 2 with one line, nothing posted; submit-review.sh checks the
# live patch again before the POST.
#
# Unattended (no --interactive): the main session runs it once per runner bundle, no question asked.
#   * config: auto_comment.mode off|shadow|live (off: exit 8, nothing to do), auto_comment.on_stop hold|comment|request_changes
#     (default hold; request_changes is not implemented and holds); any other value exits 2.
#   * ledger: unreadable (a line that is not a JSON object with repo, numeric pr and head) -> exit 8, nothing posted. A row on
#     this head that already decided it (reviewed, auto_approved, auto_commented, auto_approved_clean, shadow_comment,
#     skipped, held, uncertain) or post_failed rows that block it (one without "transient": true, or three with) -> exit 8.
#   * a STOP finding and on_stop not comment -> a `held` row, nothing posted, the bundle stays for the walk, exit 0.
#   * mode shadow -> a `shadow_comment` row, nothing posted, the KB flush, the bundle removed, exit 0.
#   * mode live, no finding and auto_comment.approve_on_clean live -> APPROVE (comments [], the draft body) through
#     `submit-review.sh post --auto-comment --triage`: preview and submit in one run, so the clean gate runs once. A
#     clean_pending refusal (exit 8) -> the row is written by that run, the bundle stays for the next tick, exit 0. Any
#     other refusal of that gate -> the one-line COMMENT (the draft body, no inline comment) through
#     `submit-review.sh post --auto-comment`, which runs no gate.
#   * mode live, no finding and approve_on_clean shadow -> the COMMENT with --triage (the gate's verdict is ledgered beside it).
#   * otherwise -> the draft as a COMMENT through `submit-review.sh post --auto-comment`.
# Interactive (--interactive): the walk of reference/walk.md is unchanged; this builds $CTX/request.json from it: event
#   and body from walk.json, one inline comment per finding whose decision is `post` (its `comment`, path, line, side).
#   A finding with decision null exits 2. Without --confirm it runs `submit-review.sh preview` and prints it whole (the
#   person reads it, then Submit or Abort); with --confirm DIGEST it rebuilds the same request and runs `submit`.
#
# Exits: 0 posted, or a decision that posts nothing by design (held, shadow, clean_pending, an interactive preview);
#   2 an input refused (a file above, an anchor, a config value, a usage error) or submit-review.sh's 2;
#   3-11 submit-review.sh's own code, passed through unchanged with its meaning and its ledger row (its header: what the
#   caller does on each; a GitHub 422, e.g. for a range that crosses sides, is its exit 6 and a `post_failed` row, never
#   retried here); 8 also for the refusals above;
#   12 posted, but the flush (KB, session log, self-assessment) did not complete: the lines not written are printed, the
#   bundle stays; never post again, write the printed lines through the ctx tools.
# Only exit 0 after a post or a shadow decision removes the bundle; every other exit keeps it, with the full script output
# in $CTX/post.log. Output: one line on stdout (an interactive preview prints the preview), e.g.
#   posted COMMENT 2 inline - https://github.com/o/r/pull/9#pullrequestreview-1 - KB +1
set -uo pipefail
KIT="$(cd "$(dirname "$0")/../../.." && pwd)"
SUBMIT="$(dirname "$0")/submit-review.sh"; APPEND="$(dirname "$0")/ledger-append.sh"
usage(){ echo "usage: post.sh CTX [--interactive [--confirm DIGEST]] [--list-waits \"S1 S2 S3\"]" >&2; exit 2; }
say(){ printf '%s\n' "$*"; }
refuse(){ local rc=$1; shift; say "refused (exit $rc) - $(printf '%s' "$*" | tr -d '\000-\037\177' | cut -c1-400)"; exit "$rc"; }

ctx=${1:-}; [ -n "$ctx" ] || usage; shift
inter=0; confirm=""; waits=()
while [ $# -gt 0 ]; do case $1 in
  --interactive) inter=1; shift;;
  --confirm) [ $# -ge 2 ] && [ -n "$2" ] || usage; confirm=$2; shift 2;;
  --list-waits) [ $# -ge 2 ] || usage; waits=(--list-waits "$2"); shift 2;;
  *) usage;; esac; done
[ -z "$confirm" ] || [ "$inter" = 1 ] || refuse 2 "--confirm belongs to --interactive (the unattended path previews and submits in one run)"

# --- the bundle, read before anything else ---
[ -d "$ctx" ] && [ ! -L "$ctx" ] || refuse 2 "$ctx is not a bundle directory (missing, or a symlink)"
ctx=$(cd "$ctx" && pwd -P)
for f in manifest.json bundle.json sheet.json triage.json; do
  [ -f "$ctx/$f" ] && [ ! -L "$ctx/$f" ] || refuse 2 "no $f in the bundle (or a symlink): run the review-runner on this PR first"
done
jq -se 'length == 1 and (.[0] | type == "object" and (.repo|type=="string") and (.repo|test("^[^/\\s]+/[^/\\s]+$")) and (.pr|type=="number") and (.head|type=="string") and (.head|test("^[0-9a-f]{40}$")))' "$ctx/manifest.json" >/dev/null 2>&1 \
  || refuse 2 "manifest.json is not one document naming repo, pr and a full head sha"
repo=$(jq -r .repo "$ctx/manifest.json"); pr=$(jq -r .pr "$ctx/manifest.json"); head=$(jq -r .head "$ctx/manifest.json")
at="$repo#$pr @${head:0:7}"
jq -se --arg r "$repo" --argjson p "$pr" --arg h "$head" 'length == 1 and (.[0] | type == "object" and .repo == $r and .pr == $p and .head == $h)' "$ctx/sheet.json" >/dev/null 2>&1 \
  || refuse 2 "sheet.json does not name $repo#$pr at ${head:0:9} (a stale or foreign sheet): run the review-runner again"
jq -e 'type == "array" and all(.[]; type == "object" and (.n|type=="number") and (.sev|type=="string"))' "$ctx/triage.json" >/dev/null 2>&1 \
  || refuse 2 "triage.json is not a findings array ([{n, sev, …}])"
kb_bullets='[]'
if [ -e "$ctx/kb.json" ] || [ -L "$ctx/kb.json" ]; then
  [ ! -L "$ctx/kb.json" ] && kb_bullets=$(jq -ce 'if type == "object" and (.bullets|type) == "array" and all(.bullets[]; type == "string" and startswith("- **") and (test("[\\n\\r]")|not) and length <= 500) then .bullets else error("bad") end' "$ctx/kb.json" 2>/dev/null) \
    || refuse 2 "kb.json must be {\"bullets\": [\"- **<rule>** — …\"]}, one line each, at most 500 characters"
fi

# --- the request ---
req="$ctx/request.json"
if [ "$inter" = 1 ]; then
  [ -f "$ctx/walk.json" ] && [ ! -L "$ctx/walk.json" ] || refuse 2 "no walk.json in the bundle: close the walk first (reference/walk.md § 5c)"
  jq -e 'type == "object" and (.event|IN("COMMENT","APPROVE","REQUEST_CHANGES")) and (.body_draft|type=="string") and (.ff_redirects|type=="array")' "$ctx/walk.json" >/dev/null 2>&1 \
    || refuse 2 "walk.json must be {\"event\": COMMENT|APPROVE|REQUEST_CHANGES, \"body_draft\": \"…\", \"ff_redirects\": […]}"
  open=$(jq -r '[.[] | select(.decision == null) | "#\(.n)"] | join(", ")' "$ctx/triage.json")
  [ -z "$open" ] || refuse 2 "finding(s) $open not walked yet (decision null): finish the walk first"
  bad=$(jq -r '[.[] | select(.decision | IN("post","body","skip","ff") | not) | "#\(.n)"] | join(", ")' "$ctx/triage.json")
  [ -z "$bad" ] || refuse 2 "finding(s) $bad carry a decision other than post, body, skip or ff"
  bad=$(jq -r '[.[] | select(.decision == "post" and ((.path|type) != "string" or (.line|type) != "number" or (.comment|type) != "string" or (.comment == ""))) | "#\(.n)"] | join(", ")' "$ctx/triage.json")
  [ -z "$bad" ] || refuse 2 "finding(s) $bad are to be posted but lack path, line or comment"
  jq -n --slurpfile t "$ctx/triage.json" --slurpfile w "$ctx/walk.json" '{event: $w[0].event, body: $w[0].body_draft,
    comments: [$t[0][] | select(.decision == "post") | {path, line, side: (.side // "RIGHT"), body: .comment}]}' > "$req.tmp" && mv "$req.tmp" "$req" \
    || refuse 2 "cannot write $req"
else
  [ -f "$ctx/request.draft.json" ] && [ ! -L "$ctx/request.draft.json" ] || refuse 2 "no request.draft.json in the bundle (an older runner): review it in the walk"
  jq -e 'type == "object" and (.body|type=="string") and (.comments|type=="array")' "$ctx/request.draft.json" >/dev/null 2>&1 \
    || refuse 2 "request.draft.json must be {\"body\": \"…\", \"comments\": […]}"
fi
draft="$ctx/request.draft.json"; [ "$inter" = 1 ] && draft=$req
aout=$(bash "$SUBMIT" anchors --request "$draft" --diffs "$ctx/diffs" 2>&1); arc=$?
[ $arc -eq 0 ] || refuse 2 "$(grep -m1 '^error:' <<<"$aout" || printf '%s' "$aout" | head -1)"

# --- the flush: KB bullets, the session-log line, the self-assessment line (SKILL.md step 8), through the ctx tools ---
CONTEXT=$(python3 "$KIT/context-db/bin/kit_profile.py" context)
ctxw(){ python3 "$KIT/context-db/bin/ctx_adapter.py" ctx "$@" >>"$ctx/post.log" 2>&1; }
unwritten=()
flush(){ # flush EVENT N-INLINE LINK -> sets kb_added; unwritten[] holds what did not land
  local ev=$1 n=$2 link=$3 name doc f ln b rule hits title author week sdoc sf line
  name=${repo#*/}; doc="pr-reviews/$name"; f="$CONTEXT/$doc.md"; kb_added=0
  if [ ! -f "$f" ]; then
    make -s -C "$KIT/context-db" new TYPE=pr-review DOMAIN=pr-reviews SLUG="$name" TITLE="$repo — PR review knowledge" >>"$ctx/post.log" 2>&1 \
      || { unwritten+=("KB doc $doc.md: could not be created (make new TYPE=pr-review)"); }
  fi
  while IFS= read -r b; do
    [ -n "$b" ] || continue
    rule=$(sed -n 's/^- \*\*\([^*]*\)\*\*.*/\1/p' <<<"$b")
    if [ -f "$f" ] && [ -n "$rule" ] && grep -qF -- "**$rule**" "$f"; then continue; fi
    ln=$( [ -f "$f" ] && grep -niE '^#{2,3} .*traps' "$f" | head -1 | cut -d: -f1)
    if [ -n "$ln" ] && ctxw insert "$f" "$b" --line "$ln"; then kb_added=$((kb_added + 1)); else unwritten+=("KB $doc.md under its traps heading: $b"); fi
  done < <(jq -r '.[]' <<<"$kb_bullets")
  hits=$(jq '[.[]? | select(.result == "hit")] | length' "$ctx/traps.json" 2>/dev/null || echo 0)
  title=$(jq -r '.pr_meta.title // ""' "$ctx/manifest.json" | tr -d '\000-\037'); author=$(jq -r '.pr_meta.author // "?"' "$ctx/manifest.json")
  line="$(date -u +%F) — #$pr $author $title — $ev, $n inline, $hits traps hit, KB +$kb_added"
  ln=$( [ -f "$f" ] && grep -n '^## Session log' "$f" | head -1 | cut -d: -f1)
  if [ -n "$ln" ]; then ctxw insert "$f" "- $line" --line "$ln" || unwritten+=("session log of $doc.md: - $line")
  elif [ -f "$f" ]; then ctxw insert "$f" $'\n## Session log\n\n'"- $line" --line "$(wc -l < "$f" | tr -d ' ')" || unwritten+=("session log of $doc.md: - $line")
  else unwritten+=("session log of $doc.md: - $line"); fi
  week=$(date -u +%G-W%V); sdoc="self-assessment/inbox/$week--pr-reviews"; sf="$CONTEXT/$sdoc.md"
  line="- $(date -u +%F) — [$repo#$pr]($link) by $author: $ev, $n inline, $(jq -r '[group_by(.sev)[] | "\(length) \(.[0].sev)"] | join(", ") | if . == "" then "no findings" else . end' "$ctx/triage.json")"
  if [ ! -f "$sf" ]; then ctxw new self-assessment "$sf" --title "$week — pr-reviews" || { unwritten+=("$sdoc.md: $line"); return; }; fi
  ctxw insert "$sf" "$line" --line "$(wc -l < "$sf" | tr -d ' ')" || unwritten+=("$sdoc.md: $line")
}
finish(){ # finish SUMMARY-LINE: the flush result, then the bundle goes (only when everything landed)
  if [ ${#unwritten[@]} -gt 0 ]; then
    say "$1 - KB +$kb_added - flush incomplete, bundle kept: $(printf '%s | ' "${unwritten[@]}" | sed 's/ | $//')"; exit 12
  fi
  local own; own=$(jq -r '"\(.repo)#\(.pr)"' "$ctx/.bundle-owner" 2>/dev/null)
  if [ "$own" = "$repo#$pr" ] && [ ! -L "$ctx" ]; then rm -rf "$ctx"; say "$1 - KB +$kb_added"
  else say "$1 - KB +$kb_added - bundle kept (no .bundle-owner naming $repo#$pr)"; fi
  exit 0
}
posted_link(){ # the review URL submit printed, else the PR's
  local u; u=$(sed -n 's/.* · url \([^ ]*\) · .*/\1/p' "$1" | head -1)
  [ -n "$u" ] && [ "$u" != null ] || u=$(jq -r '.pr_meta.html_url // empty' "$ctx/manifest.json")
  printf '%s' "${u:-https://github.com/$repo/pull/$pr}"
}
run_submit(){ # run_submit CMD ARGS… -> rc; output appended to post.log and kept in $out
  out=$(mktemp); bash "$SUBMIT" "$@" --repo "$repo" --pr "$pr" --head "$head" --request "$req" "${waits[@]}" >"$out" 2>&1; src=$?
  { echo "== submit-review.sh $1 (exit $src)"; cat "$out"; } >>"$ctx/post.log"
}
first_error(){ grep -m1 -E '^(error|config error|status: failed|status: uncertain|status: posted)' "$out" || tail -1 "$out"; }
done_posted(){ # done_posted EVENT [suffix]
  local n; n=$(jq '.comments|length' "$req")
  flush "$1" "$n" "$(posted_link "$out")"; finish "posted $1 $n inline - $(posted_link "$out")${2:-}"
}

# --- interactive ---
if [ "$inter" = 1 ]; then
  if [ -z "$confirm" ]; then bash "$SUBMIT" preview --repo "$repo" --pr "$pr" --head "$head" --request "$req"; exit $?; fi
  run_submit submit --confirm "$confirm"; cat "$out"
  [ $src -eq 0 ] || exit $src
  done_posted "$(jq -r .event "$req")"
fi

# --- unattended: config, ledger, then the decision ---
ROOT=${PR_REVIEW_HOME:-$CONTEXT/state/pr-review}; LEDGER=$ROOT/ledger.jsonl
jq -e 'type == "object"' "$ROOT/config.json" >/dev/null 2>&1 || refuse 2 "no readable config.json at $ROOT"
mode=$(jq -r '.auto_comment.mode // "off" | if type == "string" then . else tojson end' "$ROOT/config.json")
on_stop=$(jq -r '.auto_comment.on_stop // "hold" | if type == "string" then . else tojson end' "$ROOT/config.json")
aoc=$(jq -r '.auto_comment.approve_on_clean // "off" | if type == "object" then (.mode // "off") else . end | if type == "string" then . else tojson end' "$ROOT/config.json")
case $mode in off|shadow|live) ;; *) refuse 2 "auto_comment.mode is '$mode': it must be off, shadow or live";; esac
case $on_stop in hold|comment|request_changes) ;; *) refuse 2 "auto_comment.on_stop is '$on_stop': it must be hold, comment or request_changes";; esac
case $aoc in off|shadow|live) ;; *) refuse 2 "auto_comment.approve_on_clean is '$aoc': it must be off, shadow or live";; esac
[ "$mode" != off ] || refuse 8 "auto_comment.mode is off: the unattended path posts nothing"
if [ -e "$LEDGER" ]; then
  rows=$(jq -c --arg r "$repo" --argjson p "$pr" --arg h "$head" 'if type == "object" and (.repo|type) == "string" and .repo != "" and (.pr|type) == "number" and (.head|type) == "string" and .head != ""
      then select(.repo == $r and .pr == $p and .head == $h) else error("not a ledger row") end' "$LEDGER" 2>/dev/null) \
    || refuse 8 "the ledger is unreadable (a line that is no ledger row), so this head's state is unknown: nothing posted"
  seen=$(jq -rs '[.[] | select(.status | IN("reviewed","auto_approved","auto_commented","auto_approved_clean","shadow_comment","skipped","held","uncertain")) | .status] | unique | join(", ")' <<<"$rows")
  [ -z "$seen" ] || refuse 8 "the ledger already has $seen on $at: nothing posted"
  pf=$(jq -rs '[.[] | select(.status == "post_failed")] | (map(select(.transient != true)) | length) as $h | (map(select(.transient == true)) | length) as $t | if $h > 0 or $t >= 3 then "\($h) post_failed, \($t) transient" else "" end' <<<"$rows")
  [ -z "$pf" ] || refuse 8 "post_failed rows block $at ($pf): a person posts from the walk"
fi
held_row(){ # held_row REASON-OR-EMPTY
  local row; row=$(jq -nc --arg r "$repo" --argjson p "$pr" --arg h "$head" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg why "$1" '{repo:$r, pr:$p, head:$h, status:"held", ts:$ts} + (if $why == "" then {} else {reason:$why} end)')
  printf '%s\n' "$row" | bash "$APPEND" "$LEDGER" >>"$ctx/post.log" 2>&1 || refuse 9 "the held row was not written (ledger-append.sh refused it): $row"
}
stops=$(jq -r '[.[] | select(.sev == "STOP") | "#\(.n)"] | join(", ")' "$ctx/triage.json")
nfind=$(jq 'length' "$ctx/triage.json")
if [ -n "$stops" ] && [ "$on_stop" != comment ]; then
  held_row ""; say "held $at - STOP finding(s) $stops - nothing posted, the bundle stays for the walk"; exit 0
fi
if [ "$mode" = shadow ]; then
  row=$(jq -nc --arg r "$repo" --argjson p "$pr" --arg h "$head" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson n "$(jq '.comments|length' "$ctx/request.draft.json")" '{repo:$r, pr:$p, head:$h, status:"shadow_comment", ts:$ts, event:"COMMENT", comments:$n}')
  printf '%s\n' "$row" | bash "$APPEND" "$LEDGER" >>"$ctx/post.log" 2>&1 || refuse 9 "the shadow_comment row was not written (ledger-append.sh refused it): $row"
  flush "shadow COMMENT" "$(jq '.comments|length' "$ctx/request.draft.json")" "$(jq -r '.pr_meta.html_url // empty' "$ctx/manifest.json")"
  finish "shadow COMMENT $(jq '.comments|length' "$ctx/request.draft.json") inline - $at - nothing posted"
fi
comment_req(){ jq '{event: "COMMENT", body, comments}' "$ctx/request.draft.json" > "$req"; }
if [ "$nfind" = 0 ] && [ "$aoc" = live ]; then
  jq '{event: "APPROVE", body, comments: []}' "$ctx/request.draft.json" > "$req"
  run_submit post --auto-comment --triage "$ctx/triage.json"
  [ $src -eq 0 ] && done_posted APPROVE
  if [ $src -eq 8 ] && grep -q '^error: approve_on_clean gate refused' "$out"; then
    if grep -q '(clean_pending' "$out"; then say "pending APPROVE $at - required checks still running, the clean_pending row is written; the next tick runs post.sh again"; exit 0; fi
    why=$(sed -n 's/^error: approve_on_clean gate refused on [^:]*: //p' "$out" | head -1)
    jq '{event: "COMMENT", body, comments: []}' "$ctx/request.draft.json" > "$req"
    run_submit post --auto-comment
    [ $src -eq 0 ] && done_posted COMMENT " - approve refused: $(printf '%s' "$why" | cut -c1-200)"
  fi
  refuse $src "$(first_error)"
fi
comment_req
if [ "$nfind" = 0 ] && [ "$aoc" = shadow ]; then run_submit post --auto-comment --triage "$ctx/triage.json"; else run_submit post --auto-comment; fi
[ $src -eq 0 ] && done_posted COMMENT
refuse $src "$(first_error)"
