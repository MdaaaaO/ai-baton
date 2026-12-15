#!/usr/bin/env bash
# post.sh CTX [--interactive [--confirm DIGEST]] [--list-waits "S1 S2 S3"]
# post.sh CTX --check
# Turns one runner bundle (CTX, the dir fetch-context.sh printed) into one posted review, then writes the KB bullets, the last-hit
# marks of the traps traps.json names as hit, the ledger's kb_flush row (traps_hit, kb_added: the bullets that landed) and the
# self-assessment line, and removes the bundle. It never moves or deletes a KB line. The policy of the unattended path lives here, not in prose:
# reference/runner.md § `--unattended` points at this header. Every post goes through submit-review.sh (its header is the
# one home of the clean-sheet definition, the lint, the anchor and shape checks and its exit codes); nothing here loosens
# what it refuses, and every decision below rests on a file this script read itself. A case it cannot read refuses.
#
# exits (the one table of this script's codes; what the caller does is after the dash):
#   0 posted, or nothing posted by design (held, shadow, clean_pending, an interactive preview) - relay the line
#   2 an input refused: a bundle file, an anchor, a config value, a usage error, or submit-review.sh's 2 - nothing posted; the line names it
#   3 submit-review.sh's 3: the head moved or the PR is closed - nothing posted; fetch again and rerun the runner
#   4 submit-review.sh's 4: --confirm does not match the digest - nothing posted; preview again
#   5 submit-review.sh's 5: this digest was already submitted - stop, never post it again
#   6 submit-review.sh's 6: GitHub refused the POST (4xx, e.g. a 422 for a range that crosses sides) - post_failed row; a person posts
#   7 submit-review.sh's 7: uncertain - uncertain row; hold, the submit-review.sh header says how it is settled
#   8 submit-review.sh's 8: its gate refused (mode, the clean gate, the --auto coverage, own PR) - nothing posted
#   9 submit-review.sh's 9: posted, ledger write failed - stop every unattended post this tick; append the printed row
#   10 submit-review.sh's 10: a GitHub read failed, or a transient POST refusal - nothing posted; a later tick tries again
#   11 submit-review.sh's 11: uncertain and its row not written - stop every unattended post; check GitHub first
#   12 the flush did not complete: the line says "the review is on GitHub" (posted) or "nothing was sent" (shadow) - bundle kept; write the printed KB, mark and self-assessment lines through the ctx tools and append a printed ledger row with ledger-append.sh, never post again (kb_added counts only the bullets that landed: a bullet written by hand afterwards is not in it)
#   13 nothing posted, and the held or shadow_comment row was not written (ledger-append.sh refused it) - the row is printed; append it once the ledger is writable
#   14 refused before any post: auto_comment.mode off, an unreadable ledger, a head the ledger already decided, or post_failed rows that block it - nothing posted
#   15 submit-review.sh ended with a code its table does not list (a crash) - unknown whether it posted; stop, read post.log, check GitHub
#   16 held, nothing posted: the sheet has no finding and a required check on the head is still pending - the line is `pending: <check names>`, no ledger row, bundle kept; wait for the check, run post.sh again (a check that ends red goes back to the runner)
# submit-review.sh's codes 2-11 pass through unchanged with their meaning and their ledger row; it is never retried here.
#
# Reads, before any gh call (a bad one exits 2, nothing posted, one line):
#   manifest.json   one JSON document, no symlink, naming repo, pr and a 40-char head; bundle.json beside it (a complete bundle)
#   sheet.json      the runner's sheet, naming the same repo, pr and head (a sheet of another head is stale)
#   triage.json     the findings array; `decision` per finding (interactive): post | body | skip | ff (null: not walked)
#   A bundle made before post.sh (no sheet.json, bundle.json or manifest.json, or a sheet without head) is refused with one
#   line that says to fetch again: fetch-context.sh, then the review-runner.
#   request.draft.json  (unattended) {"head": "<the manifest's head>", "body": "…", "comments": [{path, line, side, body}]}:
#                   the runner's inline comments as written and the body by review-writing.md § Body (agents/review-runner.md
#                   step 6). A draft of another head (or none named) is stale. Its comments must be the triage's anchored
#                   findings, one each: as many comments as findings with a path and a line, each comment at the path, line
#                   and side of one of them; else it refuses (a draft that disagrees with its triage is not posted unattended).
#   walk.json       (interactive) {"event", "body_draft", "ff_redirects": []}: the 5c choice (reference/walk.md § 5c)
#   kb.json         optional {"bullets": ["- **<rule>** — <how>. Verified on #<pr> (<date>)."]} (a bare [] or no file: no
#                   bullet): one line each, at most 500 characters (reference/kb-writeback.md); a bullet whose bold rule is
#                   already in the KB is skipped
# Every inline anchor is checked against the bundle's diffs/ first (`submit-review.sh anchors`): a path with no
# diffs/<path>.patch or a line outside its hunks exits 2 with one line, nothing posted; submit-review.sh checks the
# live patch again before the POST.
#
# Unattended (no --interactive): the main session runs it once per runner bundle, no question asked.
#   * config: auto_comment.mode off|shadow|live (off: exit 14, nothing to do), auto_comment.on_stop hold|comment|request_changes
#     (default hold; request_changes is not implemented and holds); any other value exits 2.
#   * ledger: unreadable (a line that is not a JSON object with repo, numeric pr and head) -> exit 14, nothing posted. A row on
#     this head that already decided it (reviewed, auto_approved, auto_commented, auto_approved_clean, shadow_comment,
#     skipped, held, uncertain) or post_failed rows that block it (one without "transient": true, or three with) -> exit 14.
#   * a STOP finding and on_stop not comment -> a `held` row, nothing posted, the bundle stays for the walk, exit 0.
#   * mode shadow -> a `shadow_comment` row, nothing sent to GitHub, the KB flush, the bundle removed, exit 0.
#   * mode live, no finding and auto_comment.approve_on_clean live -> APPROVE (comments [], the draft body) through
#     `submit-review.sh post --auto-comment --triage`: preview and submit in one run, so the clean gate runs once, and
#     the head is read again right before the POST. A clean_pending refusal (exit 8) -> the row is written by that run,
#     the bundle stays for the next tick, exit 0. Any other refusal of that gate -> the one-line COMMENT (the draft body,
#     no inline comment) through `submit-review.sh post --auto-comment`, which runs no gate.
#   * mode live, no finding and approve_on_clean shadow -> the COMMENT with --triage (the gate's verdict is ledgered beside it).
#   * mode live, no finding, approve_on_clean not live, a required check on the head still pending (read here: the base branch's
#     required contexts, then the head's check-runs and statuses; a read that fails exits 10) -> nothing posted, no row, the bundle
#     stays, `pending: <names>`, exit 16. A finding keeps its COMMENT whatever runs.
#   * otherwise -> the draft as a COMMENT through `submit-review.sh post --auto-comment`. sheet.json `needs` gates only
#     the APPROVE (the clean gate); a COMMENT posts whatever it says.
# Check (--check, the runner's last step before it returns): reads the bundle, kb.json and request.draft.json with the checks the post
#   makes (the files above, the anchors), and the config values the unattended path reads (a bad one exits 2 as it does there). Where the
#   post would build an APPROVE (triage.json has no finding, auto_comment.mode and approve_on_clean are live) it applies the APPROVE
#   body rules of submit-review.sh: at most 3 lines and 300 characters, no attribution wording ("auto-approved", "by a bot"). For
#   every draft, whatever event the post builds, it applies the rules it asks of `submit-review.sh body` (the one home the post
#   path shares): no "Checked and fine", no "Not checked" beside a CI phrase, no body over 300 characters beside inline comments,
#   and no empty body without inline comments (an APPROVE the gate refuses falls back to a COMMENT). A COMMENT has none of the APPROVE rules. It reads no
#   ledger or GitHub, writes nothing and removes nothing: exit 0 with `check ok`, or exit 2 with the one line that names the cause.
# Interactive (--interactive): the walk of reference/walk.md is unchanged; this builds $CTX/request.json from it: event
#   and body from walk.json, one inline comment per finding whose decision is `post` (its `comment`, path, line, side, and
#   start_line/start_side when the finding has a range). A finding with decision null exits 2. Without --confirm it runs
#   `submit-review.sh preview` and prints it whole (the person reads it, then Submit or Abort); with --confirm DIGEST it
#   rebuilds the same request and runs `submit`.
#
# Only exit 0 after a post or a shadow decision removes the bundle, and only its own members (BUNDLE_DIRS, BUNDLE_FILES
# below): a file a person left there stays, and so does the directory then; a .bundle-owner that is a symlink, or names
# another PR, keeps it whole. Every other exit keeps it, with the full script output in $CTX/post.log. Output: one line on
# stdout (an interactive preview prints the preview), e.g.
#   posted COMMENT 2 inline - https://github.com/o/r/pull/9#pullrequestreview-1 - KB +1
set -uo pipefail
KIT="$(cd "$(dirname "$0")/../../.." && pwd)"
SUBMIT="$(dirname "$0")/submit-review.sh"; APPEND="$(dirname "$0")/ledger-append.sh"
# what fetch-context.sh, the runner, the walk and this script write into a bundle: the one list the removal reads
BUNDLE_DIRS="head base diffs repo-rules"
BUNDLE_FILES=".bundle-owner manifest.json manifest.json.tmp bundle.json bundle.json.tmp pr.json files.json files.json.tmp diff.patch
  checks.json status.json threads.json threads.raw reviews.json review_comments.json issue_comments.json errors.txt skipped.tsv
  kb-traps.md triage.json sheet.json traps.json ff.json impact.json trivial.json auto.json request.draft.json request.json request.json.tmp
  walk.json kb.json replies.draft.json replies.json sa.md post.log voice.md delta.patch prior.json delta.json delta-gate.json"
say(){ printf '%s\n' "$*"; }
leave(){ # leave CODE: exit with a code of the table above; any other code (what submit-review.sh's table lacks) is 15
  local c=$1
  [ "$c" = 0 ] && exit 0; [ "$c" = 2 ] && exit 2; [ "$c" = 3 ] && exit 3; [ "$c" = 4 ] && exit 4; [ "$c" = 5 ] && exit 5
  [ "$c" = 6 ] && exit 6; [ "$c" = 7 ] && exit 7; [ "$c" = 8 ] && exit 8; [ "$c" = 9 ] && exit 9; [ "$c" = 10 ] && exit 10
  [ "$c" = 11 ] && exit 11; [ "$c" = 12 ] && exit 12; [ "$c" = 13 ] && exit 13; [ "$c" = 14 ] && exit 14
  [ "$c" = 16 ] && exit 16
  exit 15
}
known(){ case $1 in 0|2|3|4|5|6|7|8|9|10|11|12|13|14) return 0;; *) return 1;; esac; }
refuse(){ # refuse CODE TEXT: the one result line, then leave
  local rc=$1 msg; shift; msg=$*
  known "$rc" || { msg="submit-review.sh ended with exit $rc, which its table does not list: unknown whether it posted; read post.log in the bundle and check GitHub - $msg"; rc=15; }
  say "refused (exit $rc) - $(printf '%s' "$msg" | tr -d '\000-\037\177' | cut -c1-400)"; leave "$rc"
}
usage(){ echo "usage: post.sh CTX [--interactive [--confirm DIGEST]] [--list-waits \"S1 S2 S3\"] | post.sh CTX --check" >&2; exit 2; }

ctx=${1:-}; [ -n "$ctx" ] || usage; shift
inter=0; confirm=""; waits=(); check=0
while [ $# -gt 0 ]; do case $1 in
  --interactive) inter=1; shift;;
  --check) check=1; shift;;
  --confirm) [ $# -ge 2 ] && [ -n "$2" ] || usage; confirm=$2; shift 2;;
  --list-waits) [ $# -ge 2 ] || usage; waits=(--list-waits "$2"); shift 2;;
  *) usage;; esac; done
[ "$check" = 0 ] || { [ "$inter" = 0 ] && [ -z "$confirm" ] && [ ${#waits[@]} -eq 0 ]; } || refuse 2 "--check stands alone: it takes no --interactive, --confirm or --list-waits"
[ -z "$confirm" ] || [ "$inter" = 1 ] || refuse 2 "--confirm belongs to --interactive (the unattended path previews and submits in one run)"
# the one scratch file of a submit run (the rest of the output goes to $CTX/post.log); removed on every exit
out=$(mktemp) || refuse 2 "cannot create a temp file"; trap 'rm -f "$out"' EXIT

# --- the bundle, read before anything else ---
[ -d "$ctx" ] && [ ! -L "$ctx" ] || refuse 2 "$ctx is not a bundle directory (missing, or a symlink)"
ctx=$(cd "$ctx" && pwd -P)
for f in manifest.json bundle.json sheet.json triage.json; do
  [ -f "$ctx/$f" ] && [ ! -L "$ctx/$f" ] || refuse 2 "no $f in the bundle (or a symlink): an older or unfinished bundle - fetch it again (fetch-context.sh) and run the review-runner on it"
done
jq -se 'length == 1 and (.[0] | type == "object" and (.repo|type=="string") and (.repo|test("^[^/\\s]+/[^/\\s]+$")) and (.pr|type=="number") and (.head|type=="string") and (.head|test("^[0-9a-f]{40}$")))' "$ctx/manifest.json" >/dev/null 2>&1 \
  || refuse 2 "manifest.json is not one document naming repo, pr and a full head sha: fetch the bundle again"
repo=$(jq -r .repo "$ctx/manifest.json"); pr=$(jq -r .pr "$ctx/manifest.json"); head=$(jq -r .head "$ctx/manifest.json")
at="$repo#$pr @${head:0:7}"
jq -se --arg r "$repo" --argjson p "$pr" --arg h "$head" 'length == 1 and (.[0] | type == "object" and .repo == $r and .pr == $p and .head == $h)' "$ctx/sheet.json" >/dev/null 2>&1 \
  || refuse 2 "sheet.json does not name $repo#$pr at ${head:0:9} (a stale, foreign or older runner's sheet): fetch again and run the review-runner"
jq -e 'type == "array" and all(.[]; type == "object" and (.n|type=="number") and (.sev|type=="string"))' "$ctx/triage.json" >/dev/null 2>&1 \
  || refuse 2 "triage.json is not a findings array ([{n, sev, …}])"
kb_bullets='[]'
check_kb(){ # the kb.json rules, for the post and for --check
  if [ -e "$ctx/kb.json" ] || [ -L "$ctx/kb.json" ]; then
  [ ! -L "$ctx/kb.json" ] && kb_bullets=$(jq -ce '(if type == "array" and length == 0 then {bullets: []} else . end) as $k
      | if ($k|type) == "object" and ($k.bullets|type) == "array" and all($k.bullets[]; type == "string" and startswith("- **") and (test("[\\n\\r]")|not) and length <= 500) then $k.bullets else error("bad") end' "$ctx/kb.json" 2>/dev/null) \
    || { long=$(jq -r '[(if type == "array" and length == 0 then {bullets: []} else . end) | .bullets? | arrays | to_entries[] | select((.value|type) == "string" and (.value|length) > 500) | "#\(.key + 1) has \(.value|length)"] | join(", ")' "$ctx/kb.json" 2>/dev/null)
      refuse 2 "kb.json must be {\"bullets\": [\"- **<rule>** — …\"]} (or [] for none), one line each, at most 500 characters${long:+ (bullet $long characters: shorten it)}"; }
  fi
}
check_kb

# --- the request ---
req="$ctx/request.json"
check_draft(){ # the unattended draft rules, for the post and for --check
  draft="$ctx/request.draft.json"
  [ -f "$draft" ] && [ ! -L "$draft" ] || refuse 2 "no request.draft.json in the bundle (an older runner): fetch again and run the review-runner, or review it in the walk"
  jq -e 'type == "object" and (.body|type=="string") and (.comments|type=="array") and all(.comments[]; type == "object")' "$draft" >/dev/null 2>&1 \
    || refuse 2 "request.draft.json must be {\"head\": \"<sha>\", \"body\": \"…\", \"comments\": [{…}]}"
  dh=$(jq -r '.head // "" | if type == "string" then . else "" end' "$draft")
  [ "$dh" = "$head" ] || refuse 2 "request.draft.json is for head ${dh:-none}, not ${head:0:9} (a stale or older draft): fetch again and run the review-runner"
  mis=$(jq -rn --slurpfile t "$ctx/triage.json" --slurpfile d "$draft" '
    [$t[0][] | select((.path|type) == "string" and (.line|type) == "number")] as $f | $d[0].comments as $c
    | if ($c|length) != ($f|length) then "request.draft.json has \($c|length) inline comment(s) and triage.json \($f|length) anchored finding(s)"
      else [$c[] | . as $x | select(any($f[]; .path == $x.path and .line == $x.line and (.side // "RIGHT") == ($x.side // "RIGHT")) | not) | "\(.path):\(.line)"]
        | if length > 0 then "request.draft.json comment(s) at \(join(", ")) match no anchored finding of triage.json" else "" end end' 2>/dev/null) \
    || mis="request.draft.json and triage.json cannot be compared"
  [ -z "$mis" ] || refuse 2 "$mis: the draft disagrees with its triage, so it is not posted unattended; rerun the review-runner or review it in the walk"
}
if [ "$check" = 1 ]; then
  draft="$ctx/request.draft.json"; check_draft
elif [ "$inter" = 1 ]; then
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
    comments: [$t[0][] | select(.decision == "post") | {path, line, side: (.side // "RIGHT"), body: .comment}
      + (if .start_line != null then {start_line} + (if .start_side != null then {start_side} else {} end) else {} end)]}' > "$req.tmp" && mv "$req.tmp" "$req" \
    || refuse 2 "cannot write $req"
  draft=$req
else
  check_draft
fi
CONTEXT=$(python3 "$KIT/context-db/bin/kit_profile.py" context)
read_config(){ # the unattended config, for the post and for --check: sets ROOT, LEDGER, mode, on_stop, aoc; a value it cannot use exits 2
  ROOT=${PR_REVIEW_HOME:-$CONTEXT/state/pr-review}; LEDGER=$ROOT/ledger.jsonl
  jq -e 'type == "object"' "$ROOT/config.json" >/dev/null 2>&1 || refuse 2 "no readable config.json at $ROOT"
  mode=$(jq -r '.auto_comment.mode // "off" | if type == "string" then . else tojson end' "$ROOT/config.json")
  on_stop=$(jq -r '.auto_comment.on_stop // "hold" | if type == "string" then . else tojson end' "$ROOT/config.json")
  aoc=$(jq -r '.auto_comment.approve_on_clean // "off" | if type == "object" then (.mode // "off") else . end | if type == "string" then . else tojson end' "$ROOT/config.json")
  case $mode in off|shadow|live) ;; *) refuse 2 "auto_comment.mode is '$mode': it must be off, shadow or live";; esac
  case $on_stop in hold|comment|request_changes) ;; *) refuse 2 "auto_comment.on_stop is '$on_stop': it must be hold, comment or request_changes";; esac
  case $aoc in off|shadow|live) ;; *) refuse 2 "auto_comment.approve_on_clean is '$aoc': it must be off, shadow or live";; esac
}
aout=$(bash "$SUBMIT" anchors --request "$draft" --diffs "$ctx/diffs" 2>&1); arc=$?
[ $arc -eq 0 ] || refuse 2 "$(grep -m1 '^error:' <<<"$aout" || printf '%s' "$aout" | head -1)"
if [ "$check" = 1 ]; then # the body rules the post applies: the wording rules for the event it would build, the APPROVE limits only where it builds one
  read_config
  ev=COMMENT; { [ "$(jq 'length' "$ctx/triage.json")" = 0 ] && [ "$mode" = live ] && [ "$aoc" = live ]; } && ev=APPROVE
  berr=$(bash "$SUBMIT" body --request "$draft" --event "$ev" 2>&1) \
    || refuse 2 "request.draft.json would be refused as an unattended $ev: $(grep -m1 '^error:' <<<"$berr" | sed 's/^error: //' || true) - fix the body: the wording rules and, for an APPROVE (no finding, mode and approve_on_clean live), at most 3 lines and 300 characters"
  say "check ok - $at - nothing posted"; leave 0
fi

# --- the flush: KB bullets, the ledger's kb_flush row, the self-assessment line (SKILL.md step 8), through the ctx tools ---
ctxw(){ python3 "$KIT/context-db/bin/ctx_adapter.py" ctx "$@" >>"$ctx/post.log" 2>&1; }
ins_under(){ # ins_under FILE HEADING-LINE TEXT: TEXT goes under the heading, a blank line between them and before a next heading
  local f=$1 ln=$2 t=$3 n nxt
  n=$(wc -l < "$f" | tr -d ' ')
  if [ "$n" -gt "$ln" ] && [ -z "$(sed -n "$((ln + 1))p" "$f")" ]; then ln=$((ln + 1)); else t=$'\n'"$t"; fi
  nxt=$(sed -n "$((ln + 1))p" "$f")
  case $nxt in '#'*) t="$t"$'\n';; esac
  ctxw insert "$f" "$t" --line "$ln"
}
unwritten=(); marks_note=""
flush(){ # flush EVENT N-INLINE LINK -> sets kb_added; unwritten[] holds what did not land
  local ev=$1 n=$2 link=$3 name doc f ln b rule hits author week sdoc sf line row marks e old new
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
    if [ -n "$ln" ] && ins_under "$f" "$ln" "$b"; then kb_added=$((kb_added + 1)); else unwritten+=("KB $doc.md under its traps heading: $b"); fi
  done < <(jq -r '.[]' <<<"$kb_bullets")
  # the last-hit mark (archive rule, kb-writeback.md): a `hit` in traps.json marks the KB bullet its text names by its bold rule, only when it names
  # exactly ONE bullet; no match or several -> no mark, counted as not marked. The edit replaces the one existing
  # `[last hit: #<pr>, <date>]` of that bullet's first line, or appends one to it; a first line it could damage (an unpaired
  # backtick, a fence, a table row, a trailing backslash, two marks, a line not unique in the file) is left alone and counted.
  # A mark already naming this PR and date is not written again (a second flush changes nothing). Nothing is moved or
  # deleted here: the archive rule is a step a person runs (reference/kb-writeback.md).
  # Shadow mode sends nothing, so it writes no mark either: a shadow hit must not keep a trap out of the archive (the kb_flush row still counts it).
  marked=0; unmarked=0; unmarked_list=""
  # one line per post: each hit left unmarked is named (its text cut to 40 characters) with its one reason; the first 5 are named, the rest counted
  list_jq='[.[:5][] | "\"\(.[0])\" (\(.[1]))"] | join("; ") | . + (if $n > 5 then "; +\($n - 5) more" else "" end)'
  if [ "${ev#shadow}" != "$ev" ]; then :
  elif marks=$(python3 -I -c '
import json, re, sys
kbp, tp, pr, day = sys.argv[1:5]
try:
    text, kb_ok = open(kbp, encoding="utf-8").read(), True
except Exception:  # a missing or unreadable KB file: every hit is named with that one reason, by the same code below
    text, kb_ok = "", False
try:
    traps = json.load(open(tp, encoding="utf-8"))
    hits = [t.get("trap") for t in traps if isinstance(t, dict) and t.get("result") == "hit"] if isinstance(traps, list) else []
except Exception:
    hits = []
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
MARK = re.compile(r"\[last hit: #\d+, \d{4}-\d\d-\d\d\]")
bullets, opened = [], None  # (bold rule, first line) of each top-level bullet outside a fence
for ln in text.split("\n"):
    m = FENCE.match(ln)
    if opened is not None:
        if m and m.group(1)[0] == opened[0] and len(m.group(1)) >= len(opened):
            opened = None
        continue
    if m:
        opened = m.group(1); continue
    b = re.match(r"- \*\*([^*]+)\*\*", ln)
    if b and b.group(1).strip():
        bullets.append((b.group(1).strip(), ln))
targets, notes, h_of = [], [], {}
def short(h):
    t = " ".join(h.split()).replace(chr(34), chr(39)) if isinstance(h, str) else ""  # no double quote: the hit text cannot close its own entry
    t = " ".join("".join(c for c in t if c.isprintable() or c == " ").split()) or "?"  # nor a control or format character; "?" is decided last
    return t if len(t) <= 40 else t[:39] + "\u2026"
for h in hits:
    named = {ln for rule, ln in bullets if isinstance(h, str) and rule in h}
    if len(named) == 1:
        ln = named.pop()
        if ln not in targets:
            targets.append(ln); h_of[ln] = h
    else:
        notes.append([short(h), "KB not readable" if not kb_ok else "several bullets match" if len(named) > 1 else "no bullet named"])
edits, mark = [], "[last hit: #%s, %s]" % (pr, day)
for ln in targets:
    marks = MARK.findall(ln)
    if (ln.count("`") % 2 or "```" in ln or "~~~" in ln or ln.count("|") >= 2 or ln.rstrip().endswith("\\")
            or len(marks) > 1 or text.count(ln) != 1):
        notes.append([short(h_of[ln]), "line left alone"]); continue
    if marks:
        new = ln.replace(marks[0], mark)
    else:
        body = ln.rstrip()
        new = body + " " + mark + ln[len(body):]
    edits.append([ln, new])
print(json.dumps({"edits": edits, "unmarked": len(notes), "notes": notes}))
' "$f" "$ctx/traps.json" "$pr" "$(date -u +%F)" 2>>"$ctx/post.log"); then
    unmarked=$(jq '.unmarked' <<<"$marks")
    unmarked_list=$(jq -r --argjson n "$unmarked" "[.notes[]] | $list_jq" <<<"$marks")
    while IFS= read -r e; do
      old=$(jq -r '.[0]' <<<"$e"); new=$(jq -r '.[1]' <<<"$e")
      if [ "$old" = "$new" ]; then marked=$((marked + 1))
      elif ctxw str_replace "$f" --old "$old" --new "$new"; then marked=$((marked + 1))
      else unwritten+=("last-hit mark in $doc.md: the line '$old' becomes '$new'"); fi
    done < <(jq -c '.edits[]' <<<"$marks")
  else
    unmarked=$(jq '[.[]? | select(.result == "hit")] | length' "$ctx/traps.json" 2>/dev/null) || unmarked=0
    [ "$unmarked" = 0 ] || unmarked_list="no detail (the mark step failed)"
  fi
  # the review's own record goes to the ledger, never into the KB file (#788): one `kb_flush` row with the two counts. A traps.json
  # that cannot be read leaves traps_hit out (unknown), never 0. The row is written only after this run's posted or shadow row on
  # the same head; submit-review.sh's ledger_clean_pending asks whether the head has a clean_pending row at all, so no row
  # that follows it (kb_flush, surfaced, announced, any kind) hides it and a second one is never appended
  hits=$(jq -e '[.[]? | select(.result == "hit")] | length' "$ctx/traps.json" 2>/dev/null) || hits=""
  author=$(jq -r '.pr_meta.author // "?"' "$ctx/manifest.json")
  row=$(jq -nc --arg r "$repo" --argjson p "$pr" --arg h "$head" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg ev "$ev" --argjson n "$n" --arg hits "$hits" --argjson kb "$kb_added" \
    '{repo:$r, pr:$p, head:$h, status:"kb_flush", ts:$ts, event:$ev, comments:$n, kb_added:$kb} + (if $hits == "" then {} else {traps_hit: ($hits|tonumber)} end)')
  printf '%s\n' "$row" | bash "$APPEND" "${PR_REVIEW_HOME:-$CONTEXT/state/pr-review}/ledger.jsonl" >>"$ctx/post.log" 2>&1 || unwritten+=("ledger row (ledger-append.sh refused it; append it once the ledger is writable): $row")
  marks_note=""
  if [ "${hits:-0}" != 0 ] || [ "$unmarked" != 0 ]; then
    marks_note=" - last hit +$marked"; [ "${ev#shadow}" = "$ev" ] || marks_note+=" (shadow: no mark written)"
    [ "$unmarked" = 0 ] || marks_note+=", $unmarked hit(s) not marked: $unmarked_list"
  fi
  week=$(date -u +%G-W%V); sdoc="self-assessment/inbox/$week--pr-reviews"; sf="$CONTEXT/$sdoc.md"
  line="- $(date -u +%F) — [$repo#$pr]($link) by $author: $ev, $n inline, $(jq -r '[group_by(.sev)[] | "\(length) \(.[0].sev)"] | join(", ") | if . == "" then "no findings" else . end' "$ctx/triage.json")"
  if [ ! -f "$sf" ]; then
    # the self-assessment type requires title, domain, status and updated (context-db/ctx-store/types/self-assessment.json);
    # `ctx new` takes only a title, so the week's file is written whole, with its first line, through `ctx create`
    printf -- '---\ntitle: Self-assessment inbox %s — PR reviews\ntype: self-assessment\ndomain: self-assessment\ntags: [self-assessment, pr-reviews]\nstatus: active\nupdated: %s\n---\n\n# Self-assessment inbox %s — PR reviews\n\n%s\n' \
      "$week" "$(date -u +%F)" "$week" "$line" > "$ctx/sa.md" && ctxw create "$sf" --from "$ctx/sa.md" || unwritten+=("$sdoc.md: $line")
  else
    ctxw insert "$sf" "$line" --line "$(wc -l < "$sf" | tr -d ' ')" || unwritten+=("$sdoc.md: $line")
  fi
}
remove_bundle(){ # the bundle's own members, then the directory when nothing else is left; prints the outcome's suffix
  local own m left
  if [ -L "$ctx/.bundle-owner" ] || [ ! -f "$ctx/.bundle-owner" ]; then printf ' - bundle kept (no .bundle-owner file naming %s)' "$repo#$pr"; return; fi
  own=$(jq -r '"\(.repo)#\(.pr)"' "$ctx/.bundle-owner" 2>/dev/null)
  [ "$own" = "$repo#$pr" ] || { printf ' - bundle kept (its .bundle-owner names %s)' "${own:-nothing}"; return; }
  for m in $BUNDLE_DIRS; do rm -rf "${ctx:?}/$m"; done
  for m in $BUNDLE_FILES; do rm -f "${ctx:?}/$m"; done
  if rmdir "$ctx" 2>/dev/null; then return; fi
  left=$(cd "$ctx" 2>/dev/null && ls -A | head -5 | paste -s -d, - | sed 's/,/, /g')
  printf ' - bundle emptied, the directory kept for what is not the bundle'"'"'s: %s' "$left"
}
finish(){ # finish SUMMARY-LINE POSTED(1|0): the flush result, then the bundle goes (only when everything landed)
  if [ ${#unwritten[@]} -gt 0 ]; then
    local what="the review is on GitHub, never post it again"; [ "$2" = 1 ] || what="nothing was sent to GitHub"
    say "$1 - KB +$kb_added$marks_note - flush incomplete ($what), bundle kept, still to write: $(printf '%s | ' ${unwritten[@]+"${unwritten[@]}"} | sed 's/ | $//')"; leave 12
  fi
  say "$1 - KB +$kb_added$marks_note$(remove_bundle)"
  leave 0
}
posted_link(){ # the review URL submit printed, else the PR's
  local u; u=$(sed -n 's/.* · url \([^ ]*\) · .*/\1/p' "$out" | head -1)
  [ -n "$u" ] && [ "$u" != null ] || u=$(jq -r '.pr_meta.html_url // empty' "$ctx/manifest.json")
  printf '%s' "${u:-https://github.com/$repo/pull/$pr}"
}
run_submit(){ # run_submit CMD ARGS… -> src; output appended to post.log and kept in $out
  bash "$SUBMIT" "$@" --repo "$repo" --pr "$pr" --head "$head" --request "$req" ${waits[@]+"${waits[@]}"} >"$out" 2>&1; src=$?
  { echo "== submit-review.sh $1 (exit $src)"; cat "$out"; } >>"$ctx/post.log"
}
first_error(){ # the refusal line, else submit-review.sh's last status line (exit 7: "status: uncertain", not "status: failed")
  grep -m1 -E '^(error|config error)' "$out" || { grep -E '^status: ' "$out" | tail -1 | grep . ; } || tail -1 "$out"; }
done_posted(){ # done_posted EVENT [suffix]
  local n; n=$(jq '.comments|length' "$req")
  flush "$1" "$n" "$(posted_link)"; finish "posted $1 $n inline - $(posted_link)${2:-}" 1
}

# --- interactive ---
if [ "$inter" = 1 ]; then
  if [ -z "$confirm" ]; then bash "$SUBMIT" preview --repo "$repo" --pr "$pr" --head "$head" --request "$req"; prc=$?
    [ $prc -eq 0 ] && leave 0; known "$prc" && leave "$prc"
    say "refused (exit 15) - submit-review.sh preview ended with exit $prc, which its table does not list"; leave 15
  fi
  run_submit submit --confirm "$confirm"; cat "$out"
  [ $src -eq 0 ] || refuse "$src" "$(first_error)"
  done_posted "$(jq -r .event "$req")"
fi

# --- unattended: config, ledger, then the decision ---
read_config
[ "$mode" != off ] || refuse 14 "auto_comment.mode is off: the unattended path posts nothing"
if [ -e "$LEDGER" ]; then
  rows=$(jq -c --arg r "$repo" --argjson p "$pr" --arg h "$head" 'if type == "object" and (.repo|type) == "string" and .repo != "" and (.pr|type) == "number" and (.head|type) == "string" and .head != ""
      then select(.repo == $r and .pr == $p and .head == $h) else error("not a ledger row") end' "$LEDGER" 2>/dev/null) \
    || refuse 14 "the ledger is unreadable (a line that is no ledger row), so this head's state is unknown: nothing posted"
  seen=$(jq -rs '[.[] | select(.status | IN("reviewed","auto_approved","auto_commented","auto_approved_clean","shadow_comment","skipped","held","uncertain")) | .status] | unique | join(", ")' <<<"$rows")
  [ -z "$seen" ] || refuse 14 "the ledger already has $seen on $at: nothing posted"
  pf=$(jq -rs '[.[] | select(.status == "post_failed")] | (map(select(.transient != true)) | length) as $h | (map(select(.transient == true)) | length) as $t | if $h > 0 or $t >= 3 then "\($h) post_failed, \($t) transient" else "" end' <<<"$rows")
  [ -z "$pf" ] || refuse 14 "post_failed rows block $at ($pf): a person posts from the walk"
fi
held_row(){ # held_row REASON-OR-EMPTY
  local row; row=$(jq -nc --arg r "$repo" --argjson p "$pr" --arg h "$head" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg why "$1" '{repo:$r, pr:$p, head:$h, status:"held", ts:$ts} + (if $why == "" then {} else {reason:$why} end)')
  printf '%s\n' "$row" | bash "$APPEND" "$LEDGER" >>"$ctx/post.log" 2>&1 || refuse 13 "nothing posted, and the held row was not written (ledger-append.sh refused it; append it once the ledger is writable): $row"
}
stops=$(jq -r '[.[] | select(.sev == "STOP") | "#\(.n)"] | join(", ")' "$ctx/triage.json")
nfind=$(jq 'length' "$ctx/triage.json")
if [ -n "$stops" ] && [ "$on_stop" != comment ]; then
  held_row ""; say "held $at - STOP finding(s) $stops - nothing posted, the bundle stays for the walk"; leave 0
fi
if [ "$mode" = shadow ]; then
  nc=$(jq '.comments|length' "$ctx/request.draft.json")
  row=$(jq -nc --arg r "$repo" --argjson p "$pr" --arg h "$head" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson n "$nc" '{repo:$r, pr:$p, head:$h, status:"shadow_comment", ts:$ts, event:"COMMENT", comments:$n}')
  printf '%s\n' "$row" | bash "$APPEND" "$LEDGER" >>"$ctx/post.log" 2>&1 || refuse 13 "shadow mode sent nothing, and the shadow_comment row was not written (ledger-append.sh refused it; append it once the ledger is writable): $row"
  flush "shadow COMMENT" "$nc" "$(jq -r '.pr_meta.html_url // empty' "$ctx/manifest.json")"
  finish "shadow COMMENT $nc inline - $at - shadow mode, nothing sent to GitHub" 0
fi
pending_required(){ # prints the required contexts of the head's base branch that have no finished check yet; 10 on an unreadable read
  local E='{}' live base_ref br prot rules cr st
  live=$(gh api "repos/$repo/pulls/$pr" 2>/dev/null) && base_ref=$(jq -r '.base.ref // empty' <<<"$live") && [ -n "$base_ref" ] || return 10
  br=$(gh api "repos/$repo/branches/$base_ref" 2>/dev/null) || return 10
  # classic protection needs admin rights: an unreadable answer (403, 404) is skipped, the branch summary and the rulesets carry the contexts
  prot=$(gh api "repos/$repo/branches/$base_ref/protection" 2>/dev/null) && jq -e 'type == "object"' <<<"$prot" >/dev/null 2>&1 || prot=$E
  rules=$(gh api --paginate "repos/$repo/rules/branches/$base_ref?per_page=100" 2>/dev/null) && rules=$(jq -sc 'add // []' <<<"$rules" 2>/dev/null) || return 10
  cr=$(gh api --paginate "repos/$repo/commits/$head/check-runs?per_page=100" 2>/dev/null) && cr=$(jq -sc '[.[].check_runs[]?]' <<<"$cr" 2>/dev/null) || return 10
  st=$(gh api "repos/$repo/commits/$head/status" 2>/dev/null) && st=$(jq -c '[.statuses[]?]' <<<"$st" 2>/dev/null) || return 10
  jq -rn --argjson b "$br" --argjson p "$prot" --argjson r "$rules" --argjson cr "$cr" --argjson st "$st" \
    '[($b.protection.required_status_checks.contexts // [])[], ($p.required_status_checks.contexts // [])[], ($p.required_status_checks.checks // [])[].context,
      ($r[] | select(.type=="required_status_checks") | .parameters.required_status_checks[]?.context)] | unique[] as $c
     | [$cr[] | select(.name==$c)] as $runs | [$st[] | select(.context==$c)] as $ss
     | select((any($runs[]; .status=="completed") or any($ss[]; .state != "pending")) | not) | $c' | paste -s -d, - | sed 's/,/, /g'
}
hold_if_pending(){ # a no-finding COMMENT is not posted while a required check runs: `pending: <names>`, exit 16
  local pend prc; pend=$(pending_required); prc=$?
  [ $prc -eq 0 ] || refuse 10 "nothing posted: a GitHub read of the base branch's required checks or the head's checks failed; a later tick tries again"
  [ -z "$pend" ] || { say "pending: $pend"; leave 16; }
}
if [ "$nfind" = 0 ] && [ "$aoc" != live ]; then hold_if_pending; fi
comment_req(){ jq '{event: "COMMENT", body, comments}' "$ctx/request.draft.json" > "$req"; }
if [ "$nfind" = 0 ] && [ "$aoc" = live ]; then
  jq '{event: "APPROVE", body, comments: []}' "$ctx/request.draft.json" > "$req"
  run_submit post --auto-comment --triage "$ctx/triage.json"
  [ $src -eq 0 ] && done_posted APPROVE
  if [ $src -eq 8 ] && grep -q '^error: approve_on_clean gate refused' "$out"; then
    if grep -q '(clean_pending' "$out"; then say "pending APPROVE $at - required checks still running, the clean_pending row is written; the next tick runs post.sh again"; leave 0; fi
    why=$(sed -n 's/^error: approve_on_clean gate refused on [^:]*: //p' "$out" | head -1)
    # the expired pending window is the bound of the approve path: that COMMENT posts; any other refusal holds while a check runs
    case $why in "checks still pending after "*) ;; *) hold_if_pending;; esac
    jq '{event: "COMMENT", body, comments: []}' "$ctx/request.draft.json" > "$req"
    run_submit post --auto-comment
    [ $src -eq 0 ] && done_posted COMMENT " - approve refused: $(printf '%s' "$why" | cut -c1-200)"
  fi
  refuse "$src" "$(first_error)"
fi
comment_req
if [ "$nfind" = 0 ] && [ "$aoc" = shadow ]; then run_submit post --auto-comment --triage "$ctx/triage.json"; else run_submit post --auto-comment; fi
[ $src -eq 0 ] && done_posted COMMENT
refuse "$src" "$(first_error)"
