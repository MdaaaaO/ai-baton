#!/usr/bin/env bash
# pr-scan.sh [--days N] [--limit N] [--repo owner/name]... [--pr owner/name#n]... [--quiet] [--no-cache] [--brief [--mark]]
# pr-scan.sh --mark-only --run <dir>
# --limit N caps how many candidates get enriched (up to 3 per-candidate gh calls below; a cache hit makes fewer but takes a slot), not how many
# rows are shown or counted new — `max_rows` in config.json trims the table itself.
# Builds the user's review queue: direct requests > team (CODEOWNERS) requests > sweep of configured repos.
# Read-only against GitHub AND against the ledger — the sweep writes only its files (candidates.jsonl, queue.json,
# summary.txt, and with --brief brief.md + printed.json) under a fresh $OUT run dir (latest symlink next to it); the
# ledger is written only by `--brief --mark` and `--mark-only`, after the sweep (the `--fork` path's fork is read-only).
#
# `--mark-only --run <dir>` is the separate, non-sweeping step that does the one write this skill causes: it
# takes no `gh` call, reads the NAMED run's files (read-only) and appends `surfaced` ledger rows for
# the printed (else shown) rows not surfaced yet, via `ledger-append.sh`. `--run` is required — no `latest`-symlink fallback:
# a sweep started after a brief was shown but before this runs must never mark rows the user never saw. The
# dir must resolve inside $BASE_OUT (a path escaping it is refused) and hold a finished `queue.json` (exit 5
# otherwise, same as a dir that does not exist). The main session runs this itself, via the `MARK` trailer a
# `--brief` without `--mark` ends with when it is not NO-OP — never inside the `--fork` path's fork
# (`skills/pr-scan/SKILL.md` § `--fork` fallback; the trailer's shape is `brief.py`'s MARK). A run dir marks at most once: a
# `.marked` stamp beside `queue.json` makes a second `--mark-only --run` on the same run a safe no-op, not a
# double append.
#
# `--brief` renders the brief itself (`brief.py`: the five sections of `SKILL.md` § Answer, or the single word
# `NO-OP` when new=0, hidden_new=0 and pending_auto=0) on stdout instead of the table; the summary line then goes to stderr. It
# writes `brief.md` and `printed.json` (the rows the tables printed, `[]` on NO-OP) into the run dir. `--brief
# --mark` then marks exactly those printed rows itself and drops the MARK trailer: the default `/pr-scan` call,
# where the brief goes straight to the session that shows it. `--mark-only --run` marks a run's `printed.json`
# when the run has one, else the shown rows of its `queue.json` (`pr-scan-monitor.sh` runs it after its wake line).
# `--pr owner/name#n` (repeatable; the re-review watch) narrows the sweep to the named PRs: after the union step only those keys stay,
# and a named key the union lacks is added as a `sweep` row (the stale freshness check is skipped for it; the bot rule (`github.bots`, and
# a pull author of type Bot), the open, own and draft checks and the ledger's terminal-head drop still apply; its key is then taken from the
# pull's `base.repo.full_name`, so a key typed in another case reads and writes the canonical ledger rows; a repo that cannot be read is a
# counted error, exit 1, never a row). The repo may lie outside `sweep_repos`: the direct and team searches cover the whole org. A `--pr` run is a read of those PRs only: both unattended paths (A and C)
# are closed (`single-PR run`, a slot count over rows it did not read is unreadable), it keeps every other entry of the enrichment cache
# (the prune reads the unfiltered union), writes no cache entry for a row the union lacked, and does not repoint `latest`. A key that is not
# `owner/name#n` (a name starts with a letter or digit), or whose owner is not `github.org`, is a usage error (exit 2). The header counters of a `--pr` run count only the named PRs. The kind, section and label of the named row are the
# ones a full sweep gives it; only the two unattended gates differ.
# Enrichment cache (#786): a candidate's fetched inputs (pull, reviews, threads, the trivial-check result) are kept in
# `$PR_REVIEW_HOME/enrich-cache.json` (per workspace, beside `.scan.lock`, which the sweep holds while it writes), keyed by
# `repo#n` + the `updatedAt` the list/search call gave. While that `updatedAt` is unchanged a hit reuses them: no pull call,
# no reviews call. Everything derived from the ledger (kind, prio, surfaced, C) and the bot verdict (no network: it reads
# the cached reviews) is recomputed every sweep. A hit still makes these calls, and only these: (1) trivial-check.py (about
# eight gh calls) for a direct or team row inside the size pre-filter whose cached result is eligible (an A-row — `updatedAt`
# does not move when a check run ends), is missing (null), or failed only on transient reasons (CI, unresolved threads, a human changes-request: each clears without `updatedAt` moving);
# (2) the one threads GraphQL call for a row we already reviewed on this head or whose cached `threads.mine` is above 0
# (a thread resolved without `updatedAt` moving must not leave a stale follow_up). A hit still takes an `--limit` slot.
# Only a clean enrichment is cached (no failed or degraded call, no unparseable or errored trivial-check). A bot row the
# bot rule drops keeps a smaller entry, `refused: true`: the pull and its gate result, written only when the gate did not
# apply or every reason of the refusal is on CACHE_REFUSALS (the pull alone decides it, only a PR change clears it). While
# `updatedAt` is unchanged it stands in for the pull and the gate, so the row drops again with no gh call; it is never a
# full hit (no reviews, no threads). A row waiting on the review bot, CI, threads or a person is checked live every tick.
# The reader ignores any entry not of exactly that shape, and any entry whose pull is not the row's own (its `html_url` must end in the
# key's `/<repo>/pull/<n>` and its `updated_at` is the row's): a forged or misfiled entry cannot hide a row, the live read runs. A fingerprint of the facts, the review-bot login of each repo (`review-bot <repo>`), the whole
# auto_approve block, the rule-set tag and the checksums of this script, trivial-check.py and bot-verdict.sh drops every
# entry when one changes; a changed fingerprint, an unreadable or oversized file or `--no-cache` means a full enrichment. Atomic rename.
# Exits: 0 clean; 1 a gh call failed after its retry (errors=); 2 usage/config; 3 another sweep holds the lock
# (`--brief` still prints NO-OP); 4 the ledger is not valid JSONL; 5 (--mark-only) no finished run;
# 6 (--brief) brief.py could not render; 7 (--brief --mark) the brief printed but the mark failed.
#
# kind: new = never reviewed by us; re_review = we reviewed an older head; follow_up = same head we reviewed,
# but a thread WE opened has a reply we have not answered (last comment not ours). Our own open-but-unanswered
# threads never re-surface — the open thread is the gate, not a to-do. done = our review sits on this head and
# nothing waits on us: kept (lowest prio, never counted as new) while our APPROVE / REQUEST_CHANGES stands on an
# open PR, and once for a review the kit posted (ledger `reviewed` / `auto_commented`); everything else drops.
# new (summary) = shown rows not yet `surfaced` on this (head, kind), `done` rows aside; the brief is NO-OP when new=0, hidden_new=0 and pending_auto=0 (hidden_new = unseen rows past max_rows that no brief announced yet)
# (pending_auto = C-eligible rows, cap-deferred included, with no terminal ledger status on this head, surfaced or not).
# errors= counts gh calls that failed after a retry (a failed call is never an empty queue); retries= the ones
# that recovered. Concurrency: one scan at a time (.scan.lock); `--mark-only`'s ledger append takes its own
# lock (`ledger-append.sh` — `.ledger.lock`), never `.scan.lock`: it only reads candidates.jsonl/queue.json.
set -uo pipefail
KIT=$(cd "$(dirname "$0")/../.." && pwd)
MY_REVIEW_JQ="$KIT/skills/pr-review/scripts/my-review.jq"   # the one definition of our kit review, shared with fetch-context.sh
MY_REVIEW_REASON="cannot read our kit reviews (my-review.jq failed)"   # both unattended paths refuse a row where that read failed
# shellcheck source=../_lib/portable.sh
. "$KIT/skills/_lib/portable.sh"  # epoch_to_iso, with_lock, claim_owner — GNU/Linux and macOS/BSD alike
LEDGER_APPEND=$(dirname "$0")/../pr-review/scripts/ledger-append.sh
# the workspace's .context/ (#74) the way every kit script finds it (kit_profile.py context), never from this
# script's location: on a plugin install that is Claude Code's plugin cache, wiped on update. PR_REVIEW_HOME overrides.
CTX=$(python3 "$KIT/context-db/bin/kit_profile.py" context)
[ -n "${PR_REVIEW_HOME:-}" ] || [ -d "$CTX" ] || { echo "pr-scan: no workspace .context/ found ($CTX) — run from the workspace, or set PR_REVIEW_HOME" >&2; exit 2; }
export PR_REVIEW_HOME=${PR_REVIEW_HOME:-$CTX/state/pr-review}; ROOT=$PR_REVIEW_HOME
CFG=$ROOT/config.json; LEDGER=$ROOT/ledger.jsonl; touch "$LEDGER"
# a STABLE per-user base (survives the session and the login): the 7-day run.* retention and the `latest` symlink
# below only mean something in a directory shared across sweeps. PR_SCAN_OUT overrides.
BASE_OUT=${PR_SCAN_OUT:-$(python3 "$(dirname "$0")/../../context-db/bin/kit_profile.py" scratch --stable pr-scan)} || { echo "pr-scan: cannot resolve the output dir (kit_profile.py scratch failed)" >&2; exit 2; }
[ -n "$BASE_OUT" ] || { echo "pr-scan: empty output dir" >&2; exit 2; }; mkdir -p "$BASE_OUT"
DAYS=$(jq -r .days "$CFG"); CAP=$(jq -r .enrich_cap "$CFG"); MAXROWS=$(jq -r .max_rows "$CFG")
DEEP=$(jq -r .deep_lines "$CFG")
AUTO_MODE=$(jq -r '.auto_approve.mode // "off"' "$CFG"); AUTO_BOTS=$(jq -c '.auto_approve.bot_authors // []' "$CFG")
AUTO_MAXF=$(jq -r '.auto_approve.max_files // 10' "$CFG"); AUTO_MAXL=$(jq -r '.auto_approve.max_lines // 200' "$CFG")
# unattended auto-COMMENT gate for direct review requests (opt-in, default off) — no gh calls, computed
# straight from the row's own prio/kind/author, same as the trivial-approve pre-filter above. A `re_review`
# row (we already reviewed an older head, now re-requested) is excluded by default — a re-request must not
# ride the AUTO-COMMENT trailer on the strength of the prior review's prio alone; `include_re_review` opts
# a direct re-request back in explicitly.
AUTOC_MODE=$(jq -r '.auto_comment.mode // "off"' "$CFG"); AUTOC_PRIOS=$(jq -c '.auto_comment.prios // [1]' "$CFG")
AUTOC_MAX=$(jq -r '.auto_comment.max_per_tick // 3' "$CFG")
AUTOC_REREVIEW=$(jq -r '.auto_comment.include_re_review // false' "$CFG")
# #901, a runner that died without a ledger status: a row is DEAD when `auto_comment.dead_runner_ticks` (a whole number from 1 to 100,
# default 3) `handed` ledger rows (one per `--mark` that gave the head to a runner) stand since the head's last real status AND the first of them
# is at least `auto_comment.dead_runner_minutes` (1 to 10080, default 60: a review runner's real run time, with room) old by its own `ts`.
# A dead row takes no max_per_tick slot. A bad value is a usage error (exit 2) naming the key, never a silent default.
dead_key(){ # <key> <default> <max> -> the value, or exit 2
  local v; v=$(jq -r --arg k "$1" '.auto_comment | if type == "object" and has($k) then (.[$k] | tojson) else "" end' "$CFG")
  [ -n "$v" ] || { echo "$2"; return 0; }
  [[ $v =~ ^[1-9][0-9]{0,5}$ ]] && [ "$v" -le "$3" ] || { echo "pr-scan: auto_comment.$1 must be a whole number from 1 to $3, got $v (config.json)" >&2; return 1; }
  echo "$v"
}
AUTOC_DEAD=$(dead_key dead_runner_ticks 3 100) || exit 2
AUTOC_DEADMIN=$(dead_key dead_runner_minutes 60 10080) || exit 2
# the clock: `--now EPOCH` (whole seconds, for tests: no sleep) stands in for `date`; anything else is a usage error
NOW_EPOCH=""
TRIVIAL=$(dirname "$0")/../pr-review/scripts/trivial-check.py
ROW_STATE=$(dirname "$0")/row-state.py
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"  # github.sandbox_token_prefix, if any
REPOS=()
while IFS= read -r _repo; do REPOS+=("$_repo"); done < <(jq -r '.sweep_repos[]' "$CFG")  # a loop, not a bash-4-only array builtin — macOS ships bash 3.2
MARK_ONLY=0; NO_CACHE=0; QUIET=0; MARK_RUN=""; REPO_OVERRIDE=(); BRIEF=0; MARK=0; PR_KEYS=()
while [ $# -gt 0 ]; do case $1 in
  --days) DAYS=$2; shift 2;; --limit) CAP=$2; shift 2;; --repo) REPO_OVERRIDE+=("$2"); shift 2;;
  --now) [ $# -ge 2 ] && [ -n "$2" ] || { echo "pr-scan: --now needs a value (epoch seconds)" >&2; exit 2; }; NOW_EPOCH=$2; shift 2;;
  --mark-only) MARK_ONLY=1; shift;; --run) MARK_RUN=$2; shift 2;; --quiet) QUIET=1; shift;; --no-cache) NO_CACHE=1; shift;;
  --brief) BRIEF=1; QUIET=1; shift;; --mark) MARK=1; shift;;
  --pr) [ $# -ge 2 ] || { echo "pr-scan: --pr needs a value (owner/name#n)" >&2; exit 2; }
    [[ $2 =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*#[1-9][0-9]{0,8}$ ]] || { echo "pr-scan: --pr needs owner/name#n, got '$2'" >&2; exit 2; }
    PR_KEYS+=("$2"); shift 2;;
  *) echo "usage: pr-scan.sh [--days N] [--limit N] [--repo o/r]... [--pr o/r#n]... [--quiet] [--no-cache] [--now EPOCH] [--brief [--mark]] | pr-scan.sh --mark-only --run <dir>" >&2; exit 2;; esac; done
[ -n "$NOW_EPOCH" ] || NOW_EPOCH=$(date -u +%s)
[[ $NOW_EPOCH =~ ^[0-9]{1,12}$ ]] || { echo "pr-scan: --now must be whole epoch seconds, got '$NOW_EPOCH'" >&2; exit 2; }
[ ${#REPO_OVERRIDE[@]} -gt 0 ] && REPOS=("${REPO_OVERRIDE[@]}")
[ "$MARK" = 1 ] && [ "$BRIEF" = 0 ] && { echo "pr-scan: --mark only goes with --brief (it marks the rows the brief printed)" >&2; exit 2; }
[ "${#PR_KEYS[@]}" -gt 0 ] && [ "$MARK_ONLY" = 1 ] && { echo "pr-scan: --pr narrows a sweep; --mark-only never sweeps — pick one" >&2; exit 2; }
[ "$BRIEF" = 1 ] && [ "$MARK_ONLY" = 1 ] && { echo "pr-scan: --brief sweeps; --mark-only never does — pick one" >&2; exit 2; }

# mark_run <dir> — append `surfaced` ledger rows for the run's unsurfaced printed rows: `printed.json` when the
# run has one (a `--brief` run: exactly the rows its tables printed), else the shown rows `.[:max_rows]` of
# `queue.json`. No gh call. A run dir marks at most once (`.marked`, claim_owner = the exclusive create with_lock
# uses): a second call — a re-armed loop tick firing twice, a retry after success — is a no-op, not a double
# append. Returns 0 marked / nothing to mark / already marked, 5 unreadable rows, else ledger-append.sh's code.
mark_run(){
  local dir=$1 file=$1/queue.json pick='.[:$m][]' rows arows ts rc
  [ -f "$dir/printed.json" ] && { file=$dir/printed.json; pick='.[]'; }
  if ! claim_owner "$dir/.marked"; then
    [ "$QUIET" = 1 ] || echo "pr-scan --mark-only: $dir already marked"
    return 0
  fi
  ts=$(epoch_to_iso "$NOW_EPOCH")
  rows=$(jq -c --arg ts "$ts" --argjson m "$MAXROWS" "$pick"' | select(.surfaced|not) | {repo, pr, head, status:"surfaced", ts:$ts, src, kind, auto:(.auto.eligible // false)}' "$file") \
    || { echo "pr-scan --mark-only: could not render the surfaced rows from $dir" >&2; rm -f "$dir/.marked"; return 5; }
  # the tick's hand-offs (#901), from the rows this run PRINTED only (a row the cut hid got no runner): a `handed` row per C-eligible
  # row, and a `runner_dead` row, once, for a row the sweep found dead (the ledger is read again under a lock, so two marks run out
  # of order write one). Both are bookkeeping, no status of the head.
  hrows=$(jq -c --arg ts "$ts" --argjson m "$MAXROWS" "$pick"' | (select(.kind != "done" and (.auto_comment.eligible // false) == true) | {repo, pr, head, status:"handed", ts:$ts, src, kind})' "$file") \
    || { echo "pr-scan --mark-only: could not render the handed rows from $dir" >&2; rm -f "$dir/.marked"; return 5; }
  [ -z "$hrows" ] || rows=${rows:+$rows$'\n'}$hrows
  drows=$(jq -c --arg ts "$ts" --argjson m "$MAXROWS" "$pick"' | select(.runner_dead != null and (.runner_dead.reported | not)) | {repo, pr, head, status:"runner_dead", ts:$ts, src, kind, ticks:.runner_dead.ticks}' "$file") \
    || { echo "pr-scan --mark-only: could not render the runner_dead rows from $dir" >&2; rm -f "$dir/.marked"; return 5; }
  if [ -n "$drows" ]; then
    # the ledger-append runs inside this lock (with_lock: flock, else the lock dir), so the check and the write are one step
    mark_dead_locked(){
      local fresh
      # an unparseable ledger fails the mark (the sweep reads the same failure as exit 4): never "no runner_dead yet"
      jq -s . "$LEDGER" >/dev/null 2>&1 || { echo "pr-scan --mark-only: $LEDGER is not valid JSONL — not writing runner_dead" >&2; return 5; }
      fresh=$(jq -c --slurpfile led "$LEDGER" '. as $r | select(
          [$led[] | select(.repo == $r.repo and .pr == $r.pr and .head == $r.head) | .status] as $st
          | ($st | to_entries | map(select(.value | IN("surfaced","announced","handed","runner_dead") | not)) | (last.key // -1)) as $last
          | $st[($last + 1):] | any(. == "runner_dead") | not)' <<<"$drows") || return 5
      [ -z "$fresh" ] || printf '%s\n' "$fresh" | bash "$LEDGER_APPEND" "$LEDGER"
    }
    ( n=0; until with_lock "$ROOT/.dead-report.lock"; do n=$((n + 1)); [ "$n" -lt 150 ] || exit 3; sleep 0.1; done; mark_dead_locked ); drc=$?
    if [ "$drc" != 0 ]; then rm -f "$dir/.marked"; echo "pr-scan --mark-only: the runner_dead rows were not written (rc=$drc)" >&2; return "$drc"; fi
  fi
  # the hidden unseen rows the brief named (announced.json): an `announced` row each, never `surfaced`
  if [ -f "$dir/announced.json" ]; then
    arows=$(jq -c --arg ts "$ts" '.[] | select((.surfaced|not) and (.announced|not)) | {repo, pr, head, status:"announced", ts:$ts, src, kind}' "$dir/announced.json") \
      || { echo "pr-scan --mark-only: could not render the announced rows from $dir" >&2; rm -f "$dir/.marked"; return 5; }
    [ -z "$arows" ] || rows=${rows:+$rows$'\n'}$arows
  fi
  if [ -z "$rows" ]; then
    [ "$QUIET" = 1 ] || echo "pr-scan --mark-only: nothing new to mark"
    return 0
  fi
  printf '%s\n' "$rows" | bash "$LEDGER_APPEND" "$LEDGER"; rc=$?
  if [ "$rc" != 0 ]; then
    rm -f "$dir/.marked"   # the append failed — a retry must be allowed to try again, not read as "already marked"
    echo "pr-scan --mark-only: ledger-append.sh failed (rc=$rc) — see its stderr above" >&2
  else
    [ "$QUIET" = 1 ] || echo "pr-scan --mark-only: marked $(wc -l <<<"$rows" | tr -d ' ') row(s)"
  fi
  return "$rc"
}

if [ "$MARK_ONLY" = 1 ]; then
  # the main session's step (never the read-only `--fork` tick — skills/pr-scan/SKILL.md § `--fork` fallback):
  # mark the NAMED run's printed (else shown) but unsurfaced rows, from its own files alone — no gh call. --run is
  # required (no `latest` fallback): a sweep started after the brief was shown but before this runs must
  # never mark rows the user never saw.
  [ -n "$MARK_RUN" ] || { echo "pr-scan --mark-only: --run <dir> is required (the exact run dir the brief came from, not 'latest')" >&2; exit 2; }
  BASE_REAL=$(cd "$BASE_OUT" 2>/dev/null && pwd -P) || { echo "pr-scan --mark-only: cannot resolve $BASE_OUT" >&2; exit 2; }
  DIR=$(cd "$MARK_RUN" 2>/dev/null && pwd -P) || { echo "pr-scan --mark-only: no such dir: $MARK_RUN" >&2; exit 5; }
  case "$DIR" in
    "$BASE_REAL"/*) ;;
    *) echo "pr-scan --mark-only: $MARK_RUN resolves outside $BASE_OUT — refusing" >&2; exit 2 ;;
  esac
  Q=$DIR/queue.json
  [ -f "$Q" ] || { echo "pr-scan --mark-only: $Q missing — the sweep that wrote $DIR did not finish" >&2; exit 5; }
  mark_run "$DIR"; exit $?
fi

# login, owner and bots are facts, not tuning (#48): one reader (`kit_profile.py review-facts`), never config.json —
# read after --mark-only, which needs none of them. A missing one stops the sweep with the line naming where it is set.
FACTS=$(python3 "$KIT/context-db/bin/kit_profile.py" review-facts --need login,owner) \
  || { echo "pr-scan: a GitHub fact is missing (the kit_profile line above names where to set it) — not sweeping" >&2; exit 2; }
ME=$(jq -r .login <<<"$FACTS"); OWNER=$(jq -r .owner <<<"$FACTS"); BOTS=$(jq -c .bots <<<"$FACTS")
# a `--pr` key of another owner is no PR of this queue: a usage error, never an empty success
for _k in ${PR_KEYS[@]+"${PR_KEYS[@]}"}; do
  [ "$(tr '[:upper:]' '[:lower:]' <<<"${_k%%/*}")" = "$(tr '[:upper:]' '[:lower:]' <<<"$OWNER")" ] \
    || { echo "pr-scan: --pr $_k is not in the configured GitHub org ($OWNER)" >&2; exit 2; }
done

# one scan at a time, taken before the retention sweep and the `latest` repoint: a second sweep would repeat the
# gh calls and race the first for `latest` (the ledger is written only by --mark-only, under ledger-append.sh's
# own lock); with_lock falls back to an atomic mkdir where this host has no flock (macOS without coreutils)
with_lock "$ROOT/.scan.lock" || { echo "error: another pr-scan holds $ROOT/.scan.lock — not starting a second sweep" >&2; [ "$BRIEF" = 1 ] && echo NO-OP; exit 3; }
find "$BASE_OUT" -mindepth 1 -maxdepth 1 -type d -name 'run.*' -mtime +7 -exec rm -rf {} + 2>/dev/null
OUT=$(mktemp -d "$BASE_OUT/run.$(date -u +%Y%m%dT%H%M%SZ).XXXX")
[ "${#PR_KEYS[@]}" -gt 0 ] || ln -sfn "$OUT" "$BASE_OUT/latest"   # a `--pr` run is no sweep of the queue: `latest` stays on the last full one
ERR=$OUT/errors.txt; : > "$ERR"; : > "$ERR.raw"
# epoch arithmetic + epoch_to_iso, not `date -d "-N days"` (GNU-only — BSD `date` has no `-d`)
since=$(epoch_to_iso "$(( $(date -u +%s) - DAYS * 86400 ))")

# gh_json <label> <gh args…> — 2 attempts with backoff; result (valid JSON, non-empty) lands in $RESP.
# Runs in the current shell so the failure counters survive (never call it inside $(…)).
FAILS=0; RETRIES=0; RESP=""
gh_json(){
  local label=$1 rc i; shift; RESP=""
  for i in 1 2; do
    RESP=$(gh "$@" 2>>"$ERR.raw"); rc=$?
    if [ $rc -eq 0 ] && [ -n "$RESP" ] && jq -e . >/dev/null 2>&1 <<<"$RESP"; then [ $i -eq 2 ] && RETRIES=$((RETRIES+1)); return 0; fi
    [ $i -eq 1 ] && sleep 2
  done
  FAILS=$((FAILS+1)); echo "FAIL $label (rc=$rc): $(tail -c 160 "$ERR.raw" | tr '\n' ' ')" >> "$ERR"; RESP=""; return 1
}
in_list(){ jq -e --arg a "$1" --argjson b "$2" '$b | index($a)' >/dev/null <<<"{}"; }   # in_list <item> <json array>
# fetch_threads <repo> <num> <key> — reviewThreads, cursor-paginated like pr-merge.sh's open_threads
# and reply-threads.sh (a bare first:100 silently truncates a PR with >100 threads, hiding a "mine"
# open thread on page 2 forever). Sets $RESP to the merged nodes array on success; reuses gh_json's
# retry/FAILS accounting per page, so a page that never recovers counts as an ordinary error.
fetch_threads(){
  local repo=$1 num=$2 key=$3 o=${1%/*} r=${1#*/} cursor="" raw="" page
  while :; do
    if [ -n "$cursor" ]; then
      gh_json "threads $key" api graphql -f query="$threads_q2" -F o="$o" -F r="$r" -F n="$num" -F c="$cursor" || return 1
    else
      gh_json "threads $key" api graphql -f query="$threads_q1" -F o="$o" -F r="$r" -F n="$num" || return 1
    fi
    page=$RESP
    raw+=$(jq -c '.data.repository.pullRequest.reviewThreads.nodes[]?' <<<"$page")$'\n'
    [ "$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.hasNextPage' <<<"$page")" = true ] || break
    cursor=$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.endCursor' <<<"$page")
  done
  RESP=$(jq -sc '[.[]]' <<<"$raw")
}

# 1. direct + team requests (search API: 2 calls). Drafts and the user's own PRs never enter the queue.
: > "$OUT/direct.jsonl"; : > "$OUT/team.jsonl"
if gh_json "search direct" search prs "user-review-requested:$ME" --state=open --owner="$OWNER" --limit 100 --json repository,number,updatedAt,isDraft,author; then
  jq -c --arg me "$ME" '.[] | select(.isDraft|not) | select(.author.login!=$me) | {key: "\(.repository.nameWithOwner)#\(.number)", src: "direct", updated: .updatedAt, author: .author.login, bot: (.author.is_bot // false)}' <<<"$RESP" > "$OUT/direct.jsonl"
fi
if gh_json "search team" search prs --review-requested="$ME" --state=open --owner="$OWNER" --limit 100 --json repository,number,updatedAt,isDraft,author; then
  jq -c --arg me "$ME" '.[] | select(.isDraft|not) | select(.author.login!=$me) | {key: "\(.repository.nameWithOwner)#\(.number)", src: "team", updated: .updatedAt, author: .author.login, bot: (.author.is_bot // false)}' <<<"$RESP" > "$OUT/team.jsonl"
fi
# 2. sweep repos (1 list call each) — pre-filter here, before any per-PR call: stale, bot, own, terminal ledger head.
: > "$OUT/sweep.jsonl"; pre_stale=0; pre_bot=0; pre_done=0
if [ -s "$LEDGER" ]; then
  LEDGER_JSON=$(jq -sc . "$LEDGER" 2>"$OUT/ledger.err") || { echo "FAIL ledger parse: $LEDGER is not valid JSONL ($(head -c 200 "$OUT/ledger.err"))"; exit 4; }
else LEDGER_JSON='[]'; fi
printf '%s' "$LEDGER_JSON" > "$OUT/ledger.json"   # jq reads the ledger from this file (--slurpfile), never as an argument: a big ledger would hit E2BIG
for r in ${REPOS[@]+"${REPOS[@]}"}; do  # bash 3.2 (macOS): an empty array under set -u is "unbound"
  gh_json "list $r" pr list --repo "$r" --state open --draft=false --limit 100 --json number,updatedAt,isDraft,author,headRefOid || continue
  rows=$(jq -c --arg r "$r" --arg me "$ME" --arg since "$since" --argjson bots "$BOTS" --slurpfile led "$OUT/ledger.json" '
    .[] | select(.author.login!=$me)
    | . as $p | .author.login as $a | ((.author.is_bot // false) or (($bots|index($a))!=null)) as $isbot
    | ($led[0] | map(select(.repo==$r and .pr==$p.number and .head==$p.headRefOid and (.status|IN("skipped","shadow_approve","auto_approved","shadow_comment","auto_approved_clean")))) | length) as $term
    | {key: "\($r)#\(.number)", src: "sweep", updated: .updatedAt, author: $a, bot: $isbot,
       drop: (if $isbot then "bot" elif .updatedAt < $since then "stale" elif $term>0 then "done" else "" end)}' <<<"$RESP") || { FAILS=$((FAILS+1)); echo "FAIL prefilter $r: jq error on pr list output" >> "$ERR"; continue; }
  pre_bot=$((pre_bot + $(grep -c '"drop":"bot"' <<<"$rows" || true)))
  pre_stale=$((pre_stale + $(grep -c '"drop":"stale"' <<<"$rows" || true)))
  pre_done=$((pre_done + $(grep -c '"drop":"done"' <<<"$rows" || true)))
  jq -c 'select(.drop=="") | del(.drop)' <<<"$rows" >> "$OUT/sweep.jsonl"
done
# union, best source wins (direct > team > sweep); enrich in priority order so the cap never starves a direct request
# direct and team rows go oldest-first-surfaced first (a row the cap deferred last tick was surfaced before any
# newer request, so it leads; never-surfaced rows follow, ordered by the PR's `updatedAt`, oldest first — not by when the review was requested) — the overflow never starves a
# request. Sweep rows keep newest-updated first.
cat "$OUT/direct.jsonl" "$OUT/team.jsonl" "$OUT/sweep.jsonl" | jq -sc --slurpfile led "$OUT/ledger.json" '
  group_by(.key) | map((.[0]) + {src: ([.[].src] | if index("direct") then "direct" elif index("team") then "team" else "sweep" end)})
  | map(. as $r | . + {_fs: ([$led[0][] | select(.status=="surfaced" and "\(.repo)#\(.pr)"==$r.key) | .ts] | min // "~")})
  | sort_by([(if .src=="direct" then 0 elif .src=="team" then 1 else 2 end), (if .src=="sweep" then "" else ._fs end),
             (if .src=="sweep" then (.updated|explode|map(-.)) else (.updated|explode) end)])
  | map(del(._fs)) | .[]' > "$OUT/union.jsonl" \
  || { FAILS=$((FAILS+1)); echo "FAIL union: jq could not order the requests; the queue is incomplete, not empty" >> "$ERR"; : > "$OUT/union.jsonl"; }
# --pr: keep the named keys; the cache write below still prunes against the unfiltered union (union.all.jsonl)
UNION_ALL=$OUT/union.jsonl
if [ "${#PR_KEYS[@]}" -gt 0 ]; then
  mv "$OUT/union.jsonl" "$OUT/union.all.jsonl"; UNION_ALL=$OUT/union.all.jsonl
  WANT=$(printf '%s\n' "${PR_KEYS[@]}" | jq -R . | jq -sc 'unique_by(ascii_downcase)')
  jq -sc --argjson w "$WANT" '(. as $u | ($w | map(ascii_downcase)) as $wl | [$u[] | select((.key|ascii_downcase) as $k | $wl | index($k))]) as $have
    | $have + [$w[] | select((ascii_downcase) as $k | ($have | map(.key|ascii_downcase) | index($k)) | not)
        | {key: ., src: "sweep", updated: "", author: "", bot: false, pr_only: true}] | .[]' "$OUT/union.all.jsonl" > "$OUT/union.jsonl" \
    || { FAILS=$((FAILS+1)); echo "FAIL union: jq could not apply --pr; the queue is incomplete, not empty" >> "$ERR"; : > "$OUT/union.jsonl"; }
fi
total=$(wc -l < "$OUT/union.jsonl")
[ "${#PR_KEYS[@]}" -gt 0 ] && { pre_stale=0; pre_bot=0; pre_done=0; }   # the sweep's drops are not the named PRs'

# review claims (#784): `session_claims.py list` reads the live `sessions/*/prs.tsv` claims (an `author` or `review` row of an
# active session with a heartbeat 0 to 12 h old; the caller's own claim never counts). A claim takes the claimed row off the
# unattended C path and hands its slot to the next shown row (step 4); it never changes the shown rows, their order or the A
# path. A claim file that cannot be read, a stale claim and an ended session read as no claim, so the row is treated exactly
# as it was before claims existed. The claimant is shown as `lane: <session>` in the brief (`.claimed_by`). When the reader
# fails or names a session it could not read, one note line goes to stderr (never errors.txt: the sweep is not failed by it).
claims_ok=1
CLAIMS=$(python3 "$KIT/context-db/bin/session_claims.py" list 2>"$OUT/claims.err") && jq -e 'type=="object"' >/dev/null 2>&1 <<<"$CLAIMS" || { CLAIMS='{}'; claims_ok=0; }
{ [ "$claims_ok" = 0 ] || [ -s "$OUT/claims.err" ]; } && echo "pr-scan: note: review claims were read in part or not at all (see $OUT/claims.err); an unread claim reads as no claim" >&2

# 3. enrich (3 calls per candidate: pull, reviews, threads) — the cap counts surviving candidates only
: > "$OUT/candidates.jsonl"; n=0; dropped_bot=$pre_bot; dropped_stale=$pre_stale; dropped_draft=0; dropped_done=$pre_done; dropped_skip=0; dropped_approved=0; dropped_cap=0; dropped_fail=0; degraded=0; ac_count=0
threads_q1='query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){reviewThreads(first:100){pageInfo{hasNextPage endCursor} nodes{isResolved opener:comments(first:1){nodes{author{login}}} last:comments(last:1){nodes{author{login}}}}}}}}'
threads_q2='query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){pullRequest(number:$n){reviewThreads(first:100,after:$c){pageInfo{hasNextPage endCursor} nodes{isResolved opener:comments(first:1){nodes{author{login}}} last:comments(last:1){nodes{author{login}}}}}}}}'
# the enrichment cache (header): $OUT/cache.json is the one this sweep reads; $OUT/enrich.jsonl collects the entries it keeps
CACHE_FILE=$ROOT/enrich-cache.json; : > "$OUT/enrich.jsonl"
# CACHE_REFUSALS: the only trivial-check reasons a `refused` entry may hold. Each is decided by the pull alone, and only a
# change to the PR (which moves its `updatedAt`) clears it. Not listed, so never kept: the review bot's verdict, CI, threads,
# a human changes-request, the base branch (the repo's default branch can change on its own), and any reason added later
# until it is listed here. CACHE_RULES tags this rule set: a change to either drops every entry through the fingerprint.
CACHE_RULES=r1
CACHE_REFUSALS='^(state [a-z]+|draft|own PR|not in the user'"'"'s review scope \(requested: [^)]*\)|files [0-9]+ > max_files)$'
CACHE_MAX_BYTES=33554432   # a larger file is not read: full enrichment
# the review bot is per repository (`kit_profile.py review-bot`): its inputs, `github.review_bots` and `github.review_bot` as
# stored, are the fingerprint — one read, independent of which repositories are in this union. A read that fails is its own value.
REVIEW_BOT_FP=${PR_WATCH_BOT_LOGIN:+env=$PR_WATCH_BOT_LOGIN}
if [ -z "$REVIEW_BOT_FP" ]; then
  REVIEW_BOT_FP="map=$(python3 "$KIT/context-db/bin/kit_profile.py" get github.review_bots 2>/dev/null | cksum)|key=$(python3 "$KIT/context-db/bin/kit_profile.py" get github.review_bot 2>/dev/null | cksum)"
fi
mkdir -p "$OUT/bots"
# repo_bot <repo> — sets BOT_STATE (on | off | err) and BOT_LOGIN for one repo, resolved ONCE per repo per sweep (a file per repo,
# no per-row process). `PR_WATCH_BOT_LOGIN`, when set, is the override for every repo. A resolver that exits non-zero is `err`
# and one FAIL line: never `off` (the bot-off state of a repo whose entry is empty).
repo_bot() {
  local f b
  f="$OUT/bots/$(tr '[:upper:]/' '[:lower:]_' <<<"$1")"
  if [ ! -f "$f" ]; then
    if [ -n "${PR_WATCH_BOT_LOGIN:-}" ]; then printf 'on %s\n' "$PR_WATCH_BOT_LOGIN" > "$f"
    elif b=$(python3 "$KIT/context-db/bin/kit_profile.py" review-bot "$1" 2>"$OUT/review-bot.err"); then
      if [ -n "$b" ]; then printf 'on %s\n' "$b" > "$f"; else printf 'off\n' > "$f"; fi
    else
      FAILS=$((FAILS+1)); echo "FAIL review-bot $1: $(head -c 160 "$OUT/review-bot.err" | tr '\n' ' ')" >> "$ERR"; printf 'err\n' > "$f"
    fi
  fi
  BOT_STATE=$(cut -d' ' -f1 "$f"); BOT_LOGIN=$(cut -s -d' ' -f2- "$f")
}
CACHE_FP=$(printf '%s' "v3|$CACHE_RULES|$CACHE_REFUSALS|$ME|$OWNER|$BOTS|$REVIEW_BOT_FP|$(jq -c '.owner_teams // []' <<<"$FACTS")|$AUTO_MODE|$AUTO_BOTS|$AUTO_MAXF|$AUTO_MAXL|$(jq -c '.auto_approve // {}' "$CFG")|$(cksum < "$TRIVIAL")|$(cksum < "$KIT/skills/pr-watch/bot-verdict.sh" 2>/dev/null)|$(cksum < "$0")" | cksum | cut -d' ' -f1)
cache_size=$(wc -c < "$CACHE_FILE" 2>/dev/null || echo 0); cache_size=${cache_size//[^0-9]/}
if [ "$NO_CACHE" = 0 ] && [ "${cache_size:-0}" -le "$CACHE_MAX_BYTES" ] \
   && jq -e --arg fp "$CACHE_FP" '.fp==$fp and (.entries|type=="object")' "$CACHE_FILE" >/dev/null 2>&1; then
  cp "$CACHE_FILE" "$OUT/cache.json"
else echo '{"entries":{}}' > "$OUT/cache.json"; fi
cache_hits=0
while IFS= read -r row; do
  key=$(jq -r .key <<<"$row"); src=$(jq -r .src <<<"$row"); repo=${key%#*}; num=${key##*#}
  [ "$n" -ge "$CAP" ] && { dropped_cap=$((dropped_cap+1)); continue; }
  rowupd=$(jq -r .updated <<<"$row"); pr_only=$(jq -r '.pr_only // false' <<<"$row")
  # an entry is read only when its pull is this row's pull: the key's own `/<repo>/pull/<n>` ends its `html_url` and its `updated_at`
  # is the row's. A forged or misfiled entry (another PR's pull, a closed or own-author pull under this key) is ignored: the live read runs
  pull_of="/$repo/pull/$num"
  hit=$(jq -c --arg k "$key" --arg u "$rowupd" --arg pp "$pull_of" '.entries[$k] // empty | select(.updated==$u and .complete==true
    and (.pr|type)=="object" and .pr.updated_at==$u and ((.pr.html_url|type)=="string") and (.pr.html_url|ascii_downcase|endswith($pp|ascii_downcase)))' "$OUT/cache.json")
  # a refused bot row: the pull and a gate result that is a refusal and nothing else (or no result, where the gate
  # did not apply); never a full hit, so a row it does not drop fetches its reviews and threads afresh. The reader
  # trusts nothing: any other shape (an extra key, a wrong type, a reason off CACHE_REFUSALS, a pull of another
  # `updatedAt`) is ignored and the live read runs
  rhit=""
  [ -n "$hit" ] || rhit=$(jq -c --arg k "$key" --arg u "$rowupd" --arg re "$CACHE_REFUSALS" --arg pp "$pull_of" '.entries[$k] // empty
    | select(type=="object" and keys==["auto","key","pr","refused","updated"] and .key==$k and .updated==$u and .refused==true
      and (.pr|type)=="object" and .pr.updated_at==$u and ((.pr.html_url|type)=="string") and (.pr.html_url|ascii_downcase|endswith($pp|ascii_downcase))
      and (.auto==null or ((.auto|type)=="object" and (.auto|keys)==["class","eligible","error","reasons","transient"]
        and .auto.eligible==false and .auto.class==null and .auto.transient==false and .auto.error==false
        and (.auto.reasons|type)=="array" and (.auto.reasons|length)>0
        and all(.auto.reasons[]; type=="string" and test($re)))))' "$OUT/cache.json" 2>/dev/null) || rhit=""
  if [ -n "$hit" ]; then pr=$(jq -c .pr <<<"$hit"); cache_hits=$((cache_hits+1))
  elif [ -n "$rhit" ]; then pr=$(jq -c .pr <<<"$rhit"); cache_hits=$((cache_hits+1))
  else
    gh_json "pull $key" api "repos/$repo/pulls/$num" || { dropped_fail=$((dropped_fail+1)); continue; }
    pr=$RESP
  fi
  author=$(jq -r .user.login <<<"$pr"); draft=$(jq -r .draft <<<"$pr"); upd=$(jq -r .updated_at <<<"$pr"); state=$(jq -r .state <<<"$pr")
  [ "$author" = "$ME" ] && continue
  [ "$state" = "open" ] || { dropped_done=$((dropped_done+1)); continue; }
  if [ "$pr_only" = true ]; then
    # a key only `--pr` names: the canonical repo comes from the pull, before any ledger, cache or claim read and before anything is written
    canon=$(jq -r '.base.repo.full_name // empty' <<<"$pr")
    [[ $canon =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || { dropped_fail=$((dropped_fail+1)); FAILS=$((FAILS+1)); echo "FAIL pull $key: no base.repo.full_name in the pull" >> "$ERR"; continue; }
    repo=$canon; key="$canon#$num"
    # the pre-filter's bot rule: a pull author of type Bot is dropped as `gh pr list`'s is_bot is
    [ "$(jq -r '.user.type // ""' <<<"$pr")" = Bot ] && { dropped_bot=$((dropped_bot+1)); continue; }
  fi
  [ "$draft" = "true" ] && { dropped_draft=$((dropped_draft+1)); continue; }
  # freshness applies to swept PRs only — a direct or team request is a request, however old the PR is
  # (a `--pr` run skips it: the person named the PR)
  [ "$src" = sweep ] && [ "${#PR_KEYS[@]}" = 0 ] && [[ "$upd" < "$since" ]] && { dropped_stale=$((dropped_stale+1)); continue; }
  # trivial-PR auto-approve gate (owner decision 2026-09-19): cheap pre-filter on size, then trivial-check.py (deterministic).
  # Bot authors listed in auto_approve.bot_authors (dependabot/renovate) are kept ONLY when eligible; other bots drop.
  # Auto-approve is scoped to PRs the user was asked to review (direct or via github.owner_teams) — sweep rows never run the gate.
  auto='null'; [ -n "$hit" ] && auto=$(jq -c .auto <<<"$hit"); [ -n "$rhit" ] && auto=$(jq -c .auto <<<"$rhit")
  gate=0
  if [ "$AUTO_MODE" != off ] && [ "$src" != sweep ] && [ "$(jq -r .changed_files <<<"$pr")" -le "$AUTO_MAXF" ] && [ "$(jq -r '.additions+.deletions' <<<"$pr")" -le $((AUTO_MAXL*4)) ]; then gate=1; fi
  # a row the gate does not apply to in THIS sweep (now a sweep row, auto_approve off, over the size pre-filter) never carries a
  # gate result, whatever a cached entry from an earlier sweep holds
  [ "$gate" = 0 ] && auto='null'
  # the gate runs on a miss, and on a hit whose cached result is eligible (A-row: CI moves without `updatedAt`), missing (null: first
  # seen as a sweep row), or failed only on transient reasons (`transient`: CI, unresolved threads, a human changes-request; each can clear without `updatedAt` moving); any other cached result stands
  rerun=0
  if [ "$gate" = 1 ]; then
    if [ -z "$hit" ] && [ -z "$rhit" ]; then rerun=1
    elif [ "$(jq -r 'if .==null then "yes" elif (.eligible // false) or (.transient // false) then "yes" else "no" end' <<<"$auto")" = yes ]; then rerun=1; fi
  fi
  if [ "$rerun" = 1 ]; then
    auto_raw=$(python3 "$TRIVIAL" "$repo" "$num" 2>>"$ERR.raw" || true)   # exit 1 = gh/API failure, exit 3 = config/setup problem; both still print a JSON with reasons
    auto=$(jq -c '{eligible: (.eligible // false), class,
      transient: (((.reasons // []) | length) > 0 and .class != null and all((.reasons // [])[]; test("^(required checks not green|check-runs not green|no check-runs|combined status|[0-9]+ unresolved review thread|human CHANGES_REQUESTED open)")) and ((.error // false) | not)),
      reasons: ((.reasons // [])[:3]), packages: [.packages[]? | "\(.name) \(.from)→\(.to)"], error: (.error // false)}' <<<"$auto_raw" 2>/dev/null) \
      || { auto='null'; FAILS=$((FAILS+1)); echo "FAIL trivial-check $key: unparseable output: $(head -c 160 <<<"$auto_raw" | tr '\n' ' ')" >> "$ERR"; }
    [ "$(jq -r '.error // false' <<<"$auto")" = true ] && { FAILS=$((FAILS+1)); echo "FAIL trivial-check $key: $(jq -r '.reasons[0] // ""' <<<"$auto")" >> "$ERR"; }
  fi
  if in_list "$author" "$BOTS"; then
    if in_list "$author" "$AUTO_BOTS" && [ "$(jq -r '.eligible // false' <<<"$auto")" = true ]; then :; else
      # keep the refusal for the next sweep: the pull and the gate result, only when the gate did not apply (null) or
      # every reason of a fresh, clean refusal is on CACHE_REFUSALS (all of them, not the three the row shows); a
      # refusal this sweep read from a valid entry is kept as read. Anything else (eligible, transient, an error, the
      # review bot's verdict, a reason off the list) is never kept, so this entry can only drop a row
      if [ "$NO_CACHE" = 0 ]; then
        rauto=""
        if [ "$gate" = 0 ]; then rauto=null
        elif [ "$rerun" = 1 ] && [ "$auto" != null ]; then
          rauto=$(jq -c --arg re "$CACHE_REFUSALS" 'select(.eligible==false and .class==null and ((.error // false)==false)
            and (.reasons|type)=="array" and (.reasons|length)>0 and all(.reasons[]; type=="string" and test($re)))
            | {eligible:false, class:null, reasons, transient:false, error:false}' <<<"$auto_raw" 2>/dev/null) || rauto=""
        elif [ "$rerun" = 0 ] && [ -n "$rhit" ] && [ "$auto" != null ]; then rauto=$auto
        fi
        [ -z "$rauto" ] || jq -c --arg k "$key" --arg u "$rowupd" --argjson auto "$rauto" \
          'select(.updated_at==$u) | {key:$k, updated:$u, refused:true, pr:., auto:$auto}' <<<"$pr" >> "$OUT/enrich.jsonl" 2>/dev/null
      fi
      dropped_bot=$((dropped_bot+1)); continue
    fi
  fi
  head=$(jq -r .head.sha <<<"$pr")
  # reviews: a failed fetch degrades the row (humans unknown, never dropped as done/approved) instead of hiding the PR
  reviews='[]'; deg='[]'
  if [ -n "$hit" ]; then reviews=$(jq -c .reviews <<<"$hit")
  elif gh_json "reviews $key" api --paginate "repos/$repo/pulls/$num/reviews?per_page=100"; then reviews=$(jq -sc 'add // []' <<<"$RESP"); else deg='["reviews"]'; degraded=$((degraded+1)); fi
  mine=$(jq -c --arg me "$ME" '[.[] | select(.user.login==$me and .state!="PENDING")] | last // null' <<<"$reviews")
  my_head=$(jq -r 'if .==null then "" else ((((.body // "") | [capture("pr-review:v1 head=(?<h>[0-9a-f]+)")] | first | .h) // .commit_id)) end' <<<"$mine")
  # our own review on THIS head: the standing verdict (APPROVED / CHANGES_REQUESTED — a later COMMENT of ours does
  # not replace it), else our last review there; null when we have none on this head
  mine_cur=$(jq -c --arg me "$ME" --arg h "$head" 'def rh: ((((.body // "") | [capture("pr-review:v1 head=(?<h>[0-9a-f]+)")] | first | .h) // .commit_id));
    [.[] | select(.user.login==$me and .state!="PENDING" and rh==$h)] as $cur
    | (([$cur[] | select(.state=="APPROVED" or .state=="CHANGES_REQUESTED")] | last) // ($cur | last) // null)
    | if .==null then null else {state, review_id: .id} end' <<<"$reviews")
  humans=$(jq -c --argjson b "$BOTS" --arg me "$ME" '[.[] | select((.user.login as $u | ($b|index($u))|not) and .user.login!=$me and (.state=="APPROVED" or .state=="CHANGES_REQUESTED" or (.state=="COMMENTED" and ((.body//"")|length)>0)))] | group_by(.user.login) | map({login: .[0].user.login, state: (last.state)})' <<<"$reviews")
  approved=$(jq -r '[.[] | select(.state=="APPROVED")] | length' <<<"$humans")
  changes=$(jq -r '[.[] | select(.state=="CHANGES_REQUESTED")] | length' <<<"$humans")
  threads='{"open":null,"mine":null}'
  refetch=0
  if [ -n "$hit" ]; then
    threads=$(jq -c .threads <<<"$hit")
    # a thread resolved without `updatedAt` moving: re-read the threads of a row we reviewed on this head or that holds our open thread
    # a failed re-read keeps the cached counts, counts one failure (FAILS, degraded threads) and leaves the old entry in the cache
    { [ "$my_head" = "$head" ] || [ "$(jq -r '.mine // 0' <<<"$threads")" != 0 ]; } && refetch=1
  fi
  if [ -n "$hit" ] && [ "$refetch" = 0 ]; then :
  elif fetch_threads "$repo" "$num" "$key"; then
    threads=$(jq -c --arg me "$ME" '[.[] | select(.isResolved|not)] | {open: length, mine: ([.[] | select(.opener.nodes[0].author.login==$me and .last.nodes[0].author.login!=$me)] | length)}' <<<"$RESP")
  else deg=$(jq -c '. + ["threads"]' <<<"$deg"); fi
  # keep a clean enrichment for the next sweep (before the ledger can drop the row: a done row costs gh calls too)
  # not cached: a degraded fetch, an errored or unparseable trivial-check, or a missing result where the gate applied
  if [ "$deg" = '[]' ] && [ "$(jq -r '.error // false' <<<"$auto")" != true ] && { [ "$gate" = 0 ] || [ "$auto" != null ]; }; then
    printf '%s\n%s\n' "$pr" "$reviews" | jq -sc --arg k "$key" --arg u "$rowupd" --argjson threads "$threads" --argjson auto "$auto" \
      '{key:$k, updated:$u, complete:true, pr:.[0], reviews:.[1], threads:$threads, auto:$auto}' >> "$OUT/enrich.jsonl"
  fi
  # ledger: every status ever recorded for THIS head (order-independent — no grep on serialised key order)
  lset=$(jq -c --arg repo "$repo" --argjson pr "$num" --arg h "$head" '[.[] | select(.repo==$repo and .pr==$pr and .head==$h)]' <<<"$LEDGER_JSON")
  has(){ jq -e --arg s "$1" 'map(.status) | index($s)' >/dev/null <<<"$lset"; }
  # dead runner (#901): the `handed` rows (one per `--mark` that gave this head to a runner) after the head's last real ledger status.
  # `surfaced`, `announced`, `handed` and `runner_dead` are bookkeeping, every other status is the runner (or a person) answering, which
  # clears the count. Dead = at least dead_runner_ticks of them AND the first one at least dead_runner_minutes old by its `ts` and the
  # clock (NOW_EPOCH); a `ts` that is missing or not an ISO UTC time is never dead, never guessed. Read from the whole head's rows,
  # before the transient post_failed rows below are dropped. A new head has its own rows, so starts at 0.
  rd=$(jq -c --argjson n "$AUTOC_DEAD" --argjson mins "$AUTOC_DEADMIN" --argjson now "$NOW_EPOCH" 'map(.status) as $st
    | ($st | to_entries | map(select(.value | IN("surfaced","announced","handed","runner_dead") | not)) | (last.key // -1)) as $last
    | .[($last + 1):] as $tail
    | ($tail | map(select(.status == "handed"))) as $h
    | (try ($h[0].ts | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601) catch null) as $first
    | {ticks: ($h | length), minutes: (if $first == null then null else (($now - $first) / 60 | floor) end),
       dead: (($h | length) >= $n and $first != null and ($now - $first) >= ($mins * 60)),
       reported: ($tail | any(.status == "runner_dead"))}' <<<"$lset")
  rd_dead=0; [ "$(jq -r .dead <<<"$rd")" = true ] && rd_dead=1
  # a `--pr` key the union lacked skipped the sweep's pre-filters: the one on a terminal ledger status of this head still holds
  [ "$pr_only" = true ] && jq -e 'any(.[]; .status | IN("skipped","shadow_approve","auto_approved","shadow_comment","auto_approved_clean"))' >/dev/null <<<"$lset" && { dropped_done=$((dropped_done+1)); continue; }
  # the one case where our last review does not anchor my_head (a thread reply on a new head): it reads the live head, yet every review of ours there is a
  # bodiless COMMENTED one (a thread reply shows up as one), our kit review (my-review.jq) sits on an older head, no open thread of
  # ours waits (threads.mine is 0, read), and the ledger holds no closing status for this head. my_head is then that kit review's head and
  # the row takes the re_review path a kit review on an older head takes. Anything else keeps the rule above. A failed read is an
  # error (FAILS, errors.txt), degrades the row and refuses both unattended paths
  my_review_err=0
  if [ "$my_head" = "$head" ] && [ "$(jq -r '.mine' <<<"$threads")" = 0 ]; then
    if closing=$(jq -r 'any(.[]; .status as $s | ["reviewed","auto_commented","auto_approved","auto_approved_clean","skipped","shadow_approve","shadow_comment","held","uncertain","post_failed"] | index([$s]) != null)' <<<"$lset" 2>>"$ERR.raw") \
       && kit_head=$(jq -r --arg me "$ME" --arg scope scan --arg head "$head" -f "$MY_REVIEW_JQ" <<<"$reviews" 2>>"$ERR.raw"); then
      [ "$closing" = false ] && [ -n "$kit_head" ] && my_head=$kit_head
    else
      my_review_err=1; FAILS=$((FAILS+1)); degraded=$((degraded+1)); deg=$(jq -c '. + ["reviews"] | unique' <<<"$deg")
      echo "FAIL my-review $key: $(tail -c 160 "$ERR.raw" | tr '\n' ' ')" >> "$ERR"
    fi
  fi
  # the one rule for "a post on this head ended uncertain" (submit-review.sh exit 7, any event): neither unattended path
  # (A: auto-approve, C: auto-comment) starts again on it; it is read AFTER the enrichment cache entry was written, so the cache never holds it
  # a posted row on this head (`reviewed`, `auto_commented`, `auto_approved_clean`: row-state.py's POSTED) or our review listed
  # on it wins over both `uncertain` and `post_failed` (row-state.py 5c, 5d): a person who posted from the walk clears them.
  # Row order is not read: a later uncertain row is cleared too (kind done, our open thread and submit-review's digest lock
  # stop a second post). On the C gate this changes nothing: such a row is already done or follow_up there
  posted=0; { has reviewed || has auto_commented || has auto_approved_clean || [ "$my_head" = "$head" ]; } && posted=1
  post_uncertain=0; [ "$posted" = 0 ] && has uncertain && post_uncertain=1
  # the same for a post GitHub refused, row `post_failed` (row-state.py 5d is the rule): one row without `transient` (exit 6, a
  # person fixes the request) or three transient rows (exit 10 after a 401, 429 or rate limit) block the head; fewer block nothing
  pf=""
  [ "$posted" = 1 ] || pf=$(jq -r 'map(select(.status=="post_failed")) | (map(select(.transient==true)) | length) as $t
    | if length > $t then "post failed" elif $t >= 3 then "post failed 3 times (transient)" else "" end' <<<"$lset")
  post_failed=0; [ -n "$pf" ] && post_failed=1
  # a transient row below the limit is no status of the head: it reads as if absent (not needs-you, still pending auto work)
  [ "$post_failed" = 1 ] || lset=$(jq -c 'map(select(.status!="post_failed"))' <<<"$lset")
  # and for a person's hold (`held`: a STOP finding, or a refused body): the A path stops too, not only the C path
  held=0; has held && held=1
  if [ "$auto" != null ]; then
    noauto=""
    if [ "${#PR_KEYS[@]}" -gt 0 ]; then noauto="single-PR run (--pr)"
    elif [ "$post_uncertain" = 1 ]; then noauto="post uncertain on this head"
    elif [ "$post_failed" = 1 ]; then noauto="$pf on this head"
    elif [ "$held" = 1 ]; then noauto="held on this head"
    elif [ "$my_review_err" = 1 ]; then noauto="$MY_REVIEW_REASON"; fi
    [ -z "$noauto" ] || auto=$(jq -c --arg r "$noauto" '. + {eligible: false, transient: false, reasons: [$r]}' <<<"$auto")
  fi
  lstatus=$(jq -r 'map(.status) | (if index("reviewed") then "reviewed" elif index("replied") then "replied" elif index("skipped") then "skipped" elif index("auto_approved") then "auto_approved" elif index("auto_approved_clean") then "auto_approved_clean" elif index("shadow_approve") then "shadow_approve" elif index("shadow_approve_clean") then "shadow_approve_clean" elif index("shadow_fallback") then "shadow_fallback" elif index("held") then "held" elif index("shadow_comment") then "shadow_comment" elif index("uncertain") then "uncertain" elif index("post_failed") then "post_failed" elif index("surfaced") then "surfaced" else "" end)' <<<"$lset")
  if [ "$my_head" = "$head" ] || has reviewed || has auto_commented; then
    vstate=$(jq -r '.state // ""' <<<"$mine_cur")
    if [ "$(jq -r .mine <<<"$threads")" != "0" ] && [ "$(jq -r .mine <<<"$threads")" != "null" ]; then kind=follow_up
    elif has skipped || has shadow_approve || has auto_approved || has shadow_comment || has auto_approved_clean; then dropped_done=$((dropped_done+1)); continue
    elif [ "$vstate" = APPROVED ] || [ "$vstate" = CHANGES_REQUESTED ]; then kind="done"   # our verdict stands on this head: watched while the PR is open
    elif { has reviewed || has auto_commented; } && ! jq -e '[.[] | select(.status=="surfaced" and .kind=="done")] | length > 0' >/dev/null <<<"$lset"; then kind="done"   # a review the kit posted: reported once
    else dropped_done=$((dropped_done+1)); continue; fi
  elif [ -n "$my_head" ]; then
    # our kit review sits on an older head: a `skipped` status on the live head still reads as skipped (dropped, not a re-review row)
    if has skipped; then dropped_skip=$((dropped_skip+1)); continue; fi
    kind=re_review
  elif has skipped; then dropped_skip=$((dropped_skip+1)); continue
  elif has shadow_approve || has auto_approved || has shadow_comment || has auto_approved_clean; then dropped_done=$((dropped_done+1)); continue   # shadow_fallback stays: it is an ordinary row; a `held` row stays too (interactive pr-review still needs it); shadow_approve_clean alone is not done either — only the COMMENT posted beside it (auto_commented) is
  else kind=new; fi
  if [ "$deg" = '[]' ] && [ "$approved" -gt 0 ] && [ "$src" != "direct" ] && [ "$kind" = "new" ]; then dropped_approved=$((dropped_approved+1)); continue; fi
  surfaced=$(jq -r --arg k "$kind" '[.[] | select(.status=="surfaced" and .kind==$k)] | length > 0' <<<"$lset")
  # announced: the brief named this row once as "more unseen, not shown" (an `announced` ledger row). Not seen: the row stays unseen
  announced=$(jq -r --arg k "$kind" '[.[] | select(.status=="announced" and .kind==$k)] | length > 0' <<<"$lset")
  # bot verdict: one helper, shared with fetch-context/pr-watch/pr-merge/trivial-check — pass the
  # reviews we already fetched for this candidate, so this costs no extra gh call.
  bot=""
  repo_bot "$repo"
  case $BOT_STATE in
    off) ;;                                                          # no bot configured for this repo: no verdict to expect
    err) bot="error"; degraded=$((degraded+1)); deg=$(jq -c '. + ["bot"] | unique' <<<"$deg") ;;   # the FAIL line is written; the row still renders
    *)
      rf=$(mktemp); printf '%s' "$reviews" > "$rf"
      bot_err=$(mktemp)
      bot_out=$(PR_WATCH_BOT_LOGIN=$BOT_LOGIN bash "$KIT/skills/pr-watch/bot-verdict.sh" "$repo" "$num" "$head" "$rf" 2>"$bot_err"); bot_rc=$?
      rm -f "$rf"
      case $bot_rc in
        0) bot=$bot_out ;;
        2) bot="" ;;
        *) FAILS=$((FAILS+1)); echo "FAIL bot-verdict $key: $(head -c 160 "$bot_err" | tr '\n' ' ')" >> "$ERR" ;;
      esac
      rm -f "$bot_err" ;;
  esac
  # a done row costs no enrich slot (it was dropped before it was kept) and never rides an auto path
  if [ "$kind" = "done" ]; then auto='null'; else n=$((n+1)); fi
  hlen=$(jq -r 'length' <<<"$humans")
  if [ "$kind" = "done" ]; then prio_val=6
  elif [ "$src" = direct ]; then prio_val=1
  elif [ "$kind" != new ]; then prio_val=2
  elif [ "$src" = team ] && [ "$hlen" = 0 ]; then prio_val=3
  elif [ "$hlen" = 0 ]; then prio_val=4
  else prio_val=5; fi
  # unattended auto-COMMENT gate (opt-in, `auto_comment.mode`): direct review requests only by default
  # (`prios`), never a follow-up, never a head we already reviewed, never a re-request on a PR we already
  # reviewed (unless `auto_comment.include_re_review`), never a bot author, never a head already `held` (a
  # STOP finding sent it back to the interactive walk — it stays an ordinary row but never re-counts toward
  # the cap), `uncertain` (a submit that ended in exit 7 with no review id) or blocked by `post_failed` rows (row-state.py 5d), capped at `max_per_tick` runners this tick.
  claimed_by=$(jq -r --arg k "$(tr '[:upper:]' '[:lower:]' <<<"$key")" '(.[$k] // []) | join(", ")' <<<"$CLAIMS" 2>/dev/null) || claimed_by=""
  ac_eligible=false; ac_reason="mode off"; rd_row=null
  if [ "$AUTOC_MODE" != off ]; then
    if [ "${#PR_KEYS[@]}" -gt 0 ]; then ac_reason="single-PR run (--pr)"   # the slots and the claims' freed slot are read over every row: not readable here
    elif [ "$kind" = follow_up ]; then ac_reason="follow-up"
    elif [ "$kind" = "done" ]; then ac_reason="already reviewed"
    elif [ "$kind" = re_review ] && [ "$AUTOC_REREVIEW" != true ]; then ac_reason="re-review"
    elif has held; then ac_reason="held"
    elif [ "$my_review_err" = 1 ]; then ac_reason="$MY_REVIEW_REASON"
    elif [ "$post_uncertain" = 1 ]; then ac_reason="uncertain"   # exit 7: the review may have landed; no runner posts again (row-state.py 5c)
    elif [ "$post_failed" = 1 ]; then ac_reason="$pf"   # GitHub refused the request; a person fixes it (row-state.py 5d)
    elif in_list "$author" "$BOTS"; then ac_reason="bot author"
    elif ! jq -ne --argjson p "$prio_val" --argjson list "$AUTOC_PRIOS" '$list | index($p) != null' >/dev/null; then ac_reason="prio $prio_val not in auto_comment.prios"
    elif [ "$rd_dead" = 1 ]; then ac_reason="runner died"   # the count and the age of the hand-overs are both reached, no ledger status since: no slot (#901)
    elif [ "$ac_count" -ge "$AUTOC_MAX" ]; then ac_reason="max_per_tick reached"
    else ac_eligible=true; ac_reason=""; ac_count=$((ac_count+1))
    fi
  fi
  # a claim (#784) is applied AFTER the claim-free gate above, so the slots, the shown cut and the rank below are exactly
  # what they are with no claim file (`ac_pre`). A claimed row whose claim-free answer was a slot, the cap or the prio list
  # reads `claimed by <session>` and is never C; the slot it held is handed over after the cut (step 4), to a shown row only.
  ac_pre=$ac_eligible
  [ "$ac_reason" = "runner died" ] && rd_row=$rd
  if [ -n "$claimed_by" ] && { [ "$ac_eligible" = true ] || [ "$ac_reason" = "max_per_tick reached" ] || [ "${ac_reason#prio }" != "$ac_reason" ]; }; then
    ac_eligible=false; ac_reason="claimed by $claimed_by"
  fi
  jq -nc --arg repo "$repo" --argjson pr "$num" --arg head "$head" --arg src "$src" --arg kind "$kind" --arg author "$author" \
    --arg title "$(jq -r .title <<<"$pr")" --arg upd "$upd" --arg base "$(jq -r .base.ref <<<"$pr")" \
    --argjson add "$(jq .additions <<<"$pr")" --argjson del "$(jq .deletions <<<"$pr")" --argjson files "$(jq .changed_files <<<"$pr")" \
    --argjson humans "$humans" --argjson approved "$approved" --argjson changes "$changes" --argjson threads "$threads" \
    --arg bot "$bot" --arg lstatus "$lstatus" --argjson surfaced "$surfaced" --argjson announced "$announced" --argjson deg "$deg" --argjson deep "$DEEP" --arg url "$(jq -r .html_url <<<"$pr")" --argjson auto "$auto" \
    --argjson req "$(jq -c '[.requested_reviewers[].login] + [.requested_teams[].slug | "@"+.]' <<<"$pr")" \
    --argjson prio "$prio_val" --argjson mine "$mine_cur" --argjson ac_eligible "$ac_eligible" --arg ac_reason "$ac_reason" --arg claimed_by "$claimed_by" --argjson ac_pre "$ac_pre" --argjson rdead "$rd_row" \
    '{repo:$repo, pr:$pr, head:$head, src:$src, kind:$kind, author:$author, title:$title, updated:$upd, base:$base,
      lines:($add+$del), files:$files, humans:$humans, approved:$approved, changes_requested:$changes, threads:$threads,
      bot:$bot, ledger:$lstatus, surfaced:$surfaced, announced:$announced, degraded:$deg, deep:(($add+$del)>$deep), url:$url, requested:$req, auto:$auto,
      auto_comment: {eligible:$ac_eligible, reason:$ac_reason}, claimed_by:$claimed_by, ac_pre:$ac_pre, runner_dead:$rdead,
      mine:$mine, prio:$prio}' >> "$OUT/candidates.jsonl"
done < "$OUT/union.jsonl"
# the cache for the next sweep: this sweep's clean entries over the old ones still in the union (a cap-deferred row keeps its entry)
if [ "$NO_CACHE" = 0 ]; then
  if jq -n --arg fp "$CACHE_FP" --slurpfile old "$OUT/cache.json" --slurpfile new "$OUT/enrich.jsonl" --slurpfile un "$UNION_ALL" \
      '{fp:$fp, entries: ((($old[0].entries // {}) | with_entries(select(.key as $k | any($un[]; .key==$k)))) + ($new | map(select(.updated != "")) | map({key:.key, value:.}) | from_entries))}' \
      > "$CACHE_FILE.tmp.$$" 2>>"$ERR.raw" && mv "$CACHE_FILE.tmp.$$" "$CACHE_FILE"; then :
  else rm -f "$CACHE_FILE.tmp.$$"; echo "pr-scan: warning: could not write the enrichment cache $CACHE_FILE (next sweep enriches in full)" >&2; fi
fi

# 4. rank + present — `new` and `auto` are counted over the SHOWN rows, which are exactly the rows --mark-only records
# The SHOWN rows (`.[:max_rows]`) are chosen first: every row that just turned `runner died` and is not reported yet (#901: it lost the
# C slot that kept it shown, and the brief must name it on this one sweep, so it keeps a place like a slot holder), then every C-eligible row (it already holds a max_per_tick slot, so the
# runner must get it, whatever auto_comment.prios holds), then in rank order (a stable sort): the unseen rows that need the
# user, the surfaced rows that need the user, the other unseen rows, the other surfaced rows, up to max_rows — so an unseen
# row never hides behind surfaced rows, and a surfaced row that needs the user never loses its slot to an unseen sweep row.
# A row hidden by the cut is never marked (`--mark` records `.[:max_rows]`). queue.json is that
# shown set in prio order (the printed table), followed by the rows cut off, so every `.[:$m]` reader stays right.
# If more eligible rows than max_rows exist (max_per_tick > max_rows) the first max_rows of them in slot order (candidates
# order, the order the slots were handed out: direct and team rows oldest first-surfaced then oldest `updatedAt`; sweep rows
# newest-updated first) are shown and the
# others are cut; pending_auto below still counts them, so the tick never reads NO-OP while they wait.
# NEED_DEF is the one place that says which rows need the user: a follow-up (an author replied), a row held or left
# uncertain or rejected (post_failed) by a post, a direct or team request or a re-review (prio 1 to 3); a `done` row never does. Both the cut
# below and `hidden_needs` read it.
NEED_DEF='def need: .kind != "done" and (.prio <= 3 or .kind == "follow_up" or ((.ledger // "") | IN("held","uncertain","post_failed")));'
# Claims (#784) never move this cut: it and `rk` read `ac_pre`, the claim-free C answer, so `.[:$m]` (and with it the A
# trailer, `new`, `hidden_*`) is the same with or without a claim file. Afterwards each slot a claimed row held (`ac_pre`
# true) goes to the next SHOWN row, in slot order, that is unclaimed and was deferred only by `max_per_tick reached`; a row
# outside the shown set never gains C from a claim. `ac_pre` is dropped from queue.json.
jq -s --argjson m "$MAXROWS" "$NEED_DEF"' def pre: (.ac_pre // .auto_comment.eligible // false);
  def fresh: (.runner_dead != null and (.runner_dead.reported | not));
  def rk: sort_by([.prio, (if pre then 0 else 1 end), (.updated|explode|map(-.))]);
  def id: "\(.repo)#\(.pr)";
  . as $in | rk as $all
  | ([$in[] | select(fresh)][:$m]) as $f
  | ([$in[] | select(pre)][:($m - ($f | length))]) as $e
  | ([$all[] | select((pre | not) and (fresh | not))]) as $r
  | ($r | sort_by(if (need and ((.surfaced|not))) then 0 elif need then 1 elif ((.surfaced|not) and .kind!="done") then 2 else 3 end)) as $ordered
  | ($ordered[:($m - ($e|length) - ($f|length))]) as $rs
  | (($f + $e + $rs) | rk) as $shown
  | ([$in[] | select(pre and ((.claimed_by // "") != ""))] | length) as $freed
  | ($shown | map(id)) as $sid
  | ([$in[] | select((.claimed_by // "") == "" and .auto_comment.reason == "max_per_tick reached" and (id as $k | $sid | index([$k]) != null)) | id][:$freed]) as $gain
  | ($shown + [$all[] | select(. as $x | ($shown | index([$x]) | not))])
  | map((if (id as $k | $gain | index([$k]) != null) then .auto_comment = {eligible: true, reason: ""} else . end) | del(.ac_pre))' "$OUT/candidates.jsonl" > "$OUT/queue.json"
# one `state` (+ `section`, `state_label`) per row from the row's own kind / review and the ledger's entries
# for that PR — no extra gh call, the brief renders by `.section` instead of inventing the grouping itself.
# A failure counts as a sweep error: the rows then carry no section, and that must not read as a clean tick.
if python3 "$ROW_STATE" --queue "$OUT/queue.json" --ledger "$LEDGER" > "$OUT/queue.json.state" 2>"$OUT/row-state.err"; then
  mv "$OUT/queue.json.state" "$OUT/queue.json"; cat "$OUT/row-state.err" >> "$ERR.raw"   # notes only (a glued line read whole)
else
  FAILS=$((FAILS+1)); rm -f "$OUT/queue.json.state"; cat "$OUT/row-state.err" >> "$ERR.raw"
  # the ledger is unreadable, so which heads are held or done is unknown: no row may go to an unattended path (A or C), and
  # none counts as pending auto work. Rows a person reads stay listed (New, state `?`: the brief needs no state to print them).
  # The FAIL line comes first (the monitor's wake shows the first errors.txt line), then row-state's own lines, each naming a
  # bad ledger line, in errors.txt where the brief's **Errors** line and `head -20 errors.txt` show them.
  echo "FAIL row-state: the ledger is unreadable, so no auto-approve or auto-comment row is listed and no auto work is counted; fix or remove the ledger lines named below, then sweep again" >> "$ERR"
  grep -v '^[[:space:]]*$' "$OUT/row-state.err" >> "$ERR"
  jq '[.[] | (if .auto then .auto |= (. + {eligible: false, transient: false}) else . end)
    | .auto_comment = {eligible: false, reason: "ledger unreadable"}]' "$OUT/queue.json" > "$OUT/queue.json.safe" && mv "$OUT/queue.json.safe" "$OUT/queue.json" \
    || { echo "FAIL row-state: could not clear the auto fields; the queue is dropped" >> "$ERR"; echo '[]' > "$OUT/queue.json"; }
fi
shown=$(jq --argjson m "$MAXROWS" '.[:$m] | length' "$OUT/queue.json"); cand=$(jq length "$OUT/queue.json")
newc=$(jq --argjson m "$MAXROWS" '[.[:$m][] | select((.surfaced|not) and .kind!="done")] | length' "$OUT/queue.json")
# hidden_new: unseen rows past max_rows (only when the rows that need the user and the unseen ones fill every slot), `done`
# rows aside and rows an earlier brief already announced (`announced`: a hidden row wakes a tick once; marking cannot clear it); hidden_needs: surfaced rows that need the user past max_rows (the first group alone exceeded max_rows)
hiddenneeds=$(jq --argjson m "$MAXROWS" "$NEED_DEF"' [.[$m:][] | select(need and .surfaced)] | length' "$OUT/queue.json")
hiddennew=$(jq --argjson m "$MAXROWS" '[.[$m:][] | select((.surfaced|not) and (.announced|not) and .kind!="done")] | length' "$OUT/queue.json")
autoc=$(jq --argjson m "$MAXROWS" '[.[:$m][] | select(.auto.eligible // false)] | length' "$OUT/queue.json")
# dead_new: shown rows that turned to `runner died` and are not yet reported (a `runner_dead` ledger row): news for exactly one sweep (#901)
deadnew=$(jq --argjson m "$MAXROWS" '[.[:$m][] | select(.runner_dead != null and (.runner_dead.reported | not))] | length' "$OUT/queue.json")
autocmt=$(jq --argjson m "$MAXROWS" '[.[:$m][] | select(.auto_comment.eligible // false)] | length' "$OUT/queue.json")
# pending_auto: C-eligible rows (they hold a max_per_tick slot, so they are always shown unless max_per_tick > max_rows —
# the cut ones still count, never silent) plus shown cap-deferred rows, with no terminal ledger status on this head, surfaced or not
pendauto=$(jq --argjson m "$MAXROWS" '[to_entries[] | select((.value.auto_comment.eligible // false) or (.key < $m and .value.auto_comment.reason == "max_per_tick reached")) | .value
  | select(.ledger | IN("reviewed","replied","skipped","auto_approved","auto_approved_clean","shadow_approve","shadow_comment","held","uncertain","post_failed") | not)] | length' "$OUT/queue.json")
if [ "$QUIET" = 0 ]; then
  printf '%-4s %-28s %-10s %-4s %-18s %-9s %-7s %-14s %-24s %s\n' PRIO PR SRC KIND AUTHOR LINES/F HUMANS THREADS/BOT STATE TITLE
  jq -r --argjson m "$MAXROWS" '.[:$m][]
      | (.repo|split("/")[1]) as $r | (if .surfaced then "" else " *" end) as $star
      | (if .deep then "!" elif (.auto.eligible // false) then "A" elif (.auto_comment.eligible // false) then "C" else "" end) as $bang
      | (if (.degraded|index("reviews")) then "?" else (.humans|map(.state[:3])|join(",")) end) as $h
      | ((.threads.open // "?")|tostring) as $t | ({green:"🟢",yellow:"🟡",red:"🔴"}[.bot] // "-") as $b
      | [(.prio|tostring), ($r+"#"+(.pr|tostring)+$star), .src, .kind[:4], .author[:18], ((.lines|tostring)+"/"+(.files|tostring)+$bang), (if $h=="" then "-" else $h end), ($t+"/"+$b), (.state_label // "?"), .title[:60]] | @tsv' "$OUT/queue.json" \
    | awk -F'\t' '{printf "%-4s %-28s %-10s %-4s %-18s %-9s %-7s %-14s %-24s %s\n",$1,$2,$3,$4,$5,$6,$7,$8,$9,$10}'
  echo "-- * = not surfaced before on this head; ! = over deep threshold ($DEEP lines); A = trivial-PR auto-approve eligible (mode=$AUTO_MODE); C = unattended auto-COMMENT eligible (mode=$AUTOC_MODE); ? = review state unavailable (see errors); LINES/F = added+deleted / files; HUMANS = last state per human reviewer; STATE = brief section (SKILL.md § Answer)"
fi
SUMMARY="summary: union=$total candidates=$cand shown=$shown new=$newc hidden_new=$hiddennew hidden_needs=$hiddenneeds auto=$autoc auto_mode=$AUTO_MODE auto_comment=$autocmt auto_comment_mode=$AUTOC_MODE pending_auto=$pendauto dead_new=$deadnew dropped(bots=$dropped_bot draft=$dropped_draft stale>${DAYS}d=$dropped_stale done=$dropped_done skipped=$dropped_skip approved=$dropped_approved cap=$dropped_cap failed=$dropped_fail) degraded=$degraded cache_hits=$cache_hits errors=$FAILS retries=$RETRIES out=$OUT"
printf '%s\n' "$SUMMARY" > "$OUT/summary.txt"
if [ "$BRIEF" = 1 ]; then
  # stdout carries the brief alone (or NO-OP); the summary line goes to stderr, where pr-scan-monitor.sh reads out= from it
  echo "$SUMMARY" >&2
  # github.display_names: `get` exits 1 when unset, 2 on a usage error — either way the brief prints logins
  NAMES=$(python3 "$KIT/context-db/bin/kit_profile.py" get github.display_names 2>/dev/null) || NAMES='{}'
  trailer=(); [ "$MARK" = 1 ] && trailer=(--no-trailer)
  python3 "$(dirname "$0")/brief.py" --run "$OUT" --max-rows "$MAXROWS" --names "$NAMES" --teams "$(jq -c '.owner_teams // []' <<<"$FACTS")" ${trailer[@]+"${trailer[@]}"}; brc=$?
  [ "$brc" = 0 ] || { echo "pr-scan --brief: brief.py failed (rc=$brc) — the run is in $OUT" >&2; exit 6; }
  if [ "$MARK" = 1 ]; then
    mark_run "$OUT" || { echo "pr-scan --brief --mark: the brief printed but its rows were not marked — run: bash $0 --mark-only --run '$OUT'" >&2; exit 7; }
  fi
else
  echo "$SUMMARY"
fi
# the sweep itself never writes the ledger — `--brief --mark` above, or `--mark-only` as a separate step (see header)
[ "$FAILS" -eq 0 ]
