#!/usr/bin/env bash
# The decision of .github/workflows/ci-retry.yml: re-run the failed jobs of a finished `ci` run when every job
# that did not succeed is one GitHub never gave a machine, and nothing else.
#
#   GH_TOKEN=... REPO=<o>/<r> RUN_ID=<ci run id> [RUN_ATTEMPT=<n>] .github/scripts/ci-retry.sh
#   RUN_ATTEMPT          the attempt that finished (the workflow passes the event's); default: the run's latest
#   CI_RETRY_DRY=1 ...   decides and says so, never re-runs (read-only: safe to point at any real run)
#
# A job counts as dropped only when ALL of these hold for it in the run's latest attempt: it concluded
# `cancelled`, it has no steps and no runner (runner_id 0 or null), and its check run carries GitHub's
# annotation "... not acquired by Runner ..." (any case). A job cancelled in the queue by a newer push or by a person
# looks the same in every field but the annotation ("... higher priority waiting request ...", "... canceled by @..."),
# so the annotation is what decides; a bare job with any other annotation, or none, is a warning and no re-run.
#
# It re-runs only when, in this order:
#   - the run completed with conclusion `failure` (a run a newer push or a person cancelled concludes `cancelled`);
#   - the attempt that just finished is below CI_RETRY_MAX_ATTEMPTS (default 4: four attempts in all) — a re-run's
#     completion starts ci-retry.yml again (see its header), so this cap is what ends the loop;
#   - every job that is neither `success` nor `skipped` is dropped (one job whose steps ran, or one cancelled
#     for any other reason, and nothing is re-run);
#   - for a pull_request run: it is the newest `ci` run of its branch, and an open pull request still has the
#     run's head sha as its head. Re-running an older run would cancel the newer one through ci.yml's
#     cancel-in-progress. Checked last, right before the re-run.
# Every "no" is one `::notice` line saying why; an API answer that is missing or unreadable is one `::warning`
# line and no re-run, never a guess. Exit status is 0 either way: this script never turns a run red.
# It reads job metadata only — no checkout, no code of the run it judges. Needs: actions write (the re-run;
# read for runs and jobs), checks read (annotations), pull-requests read (the head check); the workflow's
# contents read is for fetching this script.
set -uo pipefail

: "${REPO:?}" "${RUN_ID:?}"
max="${CI_RETRY_MAX_ATTEMPTS:-4}"
dry="${CI_RETRY_DRY:-}"
tag="run $RUN_ID"

# A job name comes from the run's own ci.yml, which a pull request can change: one line, whatever it holds, so it
# can never start a workflow command of its own.
say() { local msg="$2"; echo "::$1 title=ci-retry::$tag — ${msg//[$'\r\n']/ }"; }
no() { say notice "no re-run: $1"; exit 0; }
warn() { say warning "no re-run: $1"; exit 0; }
# get <var> <path> <jq filter> [jq args]: sets <var> to the filter's output (never inside $(...), so that a warning
# ends the script, not a subshell). A failed call, an unreadable body or a null answer is a warning.
get() {
  local var=$1 path=$2 filter=$3 body out
  shift 3
  body=$(gh api "$path" 2>/dev/null) || warn "could not read $path"
  out=$(jq -er "$@" "$filter" <<< "$body" 2>/dev/null) || warn "unreadable answer from $path"
  printf -v "$var" '%s' "$out"
}

run='' attempt_run='' jobs='' notes='' newest='' heads=''
fields='if (.status | type) != "string" or (.run_attempt | type) != "number" or (.head_sha | type) != "string"
  then error("not a run") else [.status, (.conclusion // "none"), .run_attempt, .event, .head_sha, .head_branch,
  .workflow_id] | map(tostring) | join("\t") end'
get run "repos/$REPO/actions/runs/$RUN_ID" "$fields"
IFS=$'\t' read -r status conclusion latest event sha branch workflow <<< "$run"
attempt="${RUN_ATTEMPT:-$latest}"
[[ "$attempt" =~ ^[0-9]+$ && "$latest" =~ ^[0-9]+$ ]] || warn "attempt '$attempt' / '$latest' is not a number"
tag="run $RUN_ID attempt $attempt"
if [ "$attempt" != "$latest" ]; then  # an older attempt: judge that one, then say a newer one exists
  get attempt_run "repos/$REPO/actions/runs/$RUN_ID/attempts/$attempt" "$fields"
  IFS=$'\t' read -r status conclusion _ <<< "$attempt_run"
fi
[ "$status" = completed ] || no "the run is $status"
[ "$conclusion" = failure ] || no "the run concluded $conclusion"
[ "$attempt" -lt "$max" ] || no "attempt $attempt of $max — the attempts are used up"

# One line per job that neither succeeded nor was skipped: id, name, status, conclusion and its shape — `bare`
# (cancelled, no steps, no runner) or `ran`. A page that does not hold every job is unreadable, not a guess.
get jobs "repos/$REPO/actions/runs/$RUN_ID/attempts/$attempt/jobs?per_page=100" \
  'if (.jobs | length) != .total_count then error("more jobs than one page") else
     [.jobs[] | select(.conclusion != "success" and .conclusion != "skipped")
      | [.id, (.name | gsub("[\\t\\r\\n]"; " ")), .status, (.conclusion // "none"),
         (if .conclusion == "cancelled" and ((.steps // []) | length) == 0 and (.runner_id // 0) == 0
          then "bare" else "ran" end)]
      | map(tostring) | join("\t")] | join("\n") end'
[ -n "$jobs" ] || no "no job of this attempt failed"
dropped=()
while IFS=$'\t' read -r id name jstatus jconclusion shape; do
  [ "$jstatus" = completed ] || no "job '$name' is $jstatus"
  [ "$shape" = bare ] || no "job '$name' concluded $jconclusion after it got a machine"
  get notes "repos/$REPO/check-runs/$id/annotations?per_page=100" \
    'if type != "array" then error("not a list") else [.[] | (.message // "") | gsub("[\\r\\n]"; " ")] | join(" | ") end'
  # GitHub's wording, any case: a drop; a cancel by a newer push or a person: no; anything else is unknown, so a warning.
  # tr, not ${notes,,}: the suite also runs this under the bash 3.2 of macOS.
  case "$(printf '%s' "$notes" | tr '[:upper:]' '[:lower:]')" in
    *"not acquired by runner"*) dropped+=("$name") ;;
    *"higher priority waiting request"* | *"canceled by @"*)
      no "job '$name' was cancelled before it got a machine, not dropped ($notes)" ;;
    *) warn "unrecognised annotation on job '$name', which never got a machine (${notes:-none})" ;;
  esac
done <<< "$jobs"

[ "$attempt" = "$latest" ] || no "every bad job was dropped, but attempt $latest has started since"

if [ "$event" = pull_request ]; then
  branch_q=$(jq -rn --arg b "$branch" '$b | @uri')
  get newest "repos/$REPO/actions/workflows/$workflow/runs?branch=$branch_q&event=pull_request&per_page=1" \
    '.workflow_runs[0].id | numbers | tostring'
  [ "$newest" = "$RUN_ID" ] || no "a newer ci run ($newest) exists for $branch — re-running this one would cancel it"
  get heads "repos/$REPO/commits/$sha/pulls" \
    'if type != "array" then error("not a list") else [.[] | select(.state == "open" and .head.ref == $b) | "\(.number) \(.head.sha)"] | join("\n") end' --arg b "$branch"
  [ -n "$heads" ] || no "no open pull request of $branch has this commit"
  [ "$(wc -l <<< "$heads")" -eq 1 ] || no "more than one open pull request of $branch has this commit"
  [ "${heads#* }" = "$sha" ] || no "the head of pull request #${heads%% *} moved on to ${heads#* }"
fi

what="${#dropped[@]} job(s) GitHub never gave a machine: $(printf '%s; ' "${dropped[@]}")"
if [ -n "$dry" ]; then
  say notice "would re-run the failed jobs (dry run), ${what%; }"
  exit 0
fi
gh api -X POST "repos/$REPO/actions/runs/$RUN_ID/rerun-failed-jobs" > /dev/null 2>&1 \
  || warn "the re-run request failed"
say notice "re-ran the failed jobs (attempt $((attempt + 1)) of $max), ${what%; }"
