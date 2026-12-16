---
name: pr-scan
description: "Review-queue sweep: direct and team requests, then open PRs minus bots, drafts and seen heads. A script renders the <=8-row brief or NO-OP in one call, no fork; hand a row to `pr-review`. Use when sweeping the queue, often armed with `/loop 2h /pr-scan` (`--monitor`, `--fork` options)."
metadata:
  version: "46"
  updated: "2026-12-06"
  reviewed: "2026-12-03"
  facts: "github.display_names"
argument-hint: "[--monitor [--every SECONDS] | --fork] [--days N] [--limit N (enrich cap, not row count — max_rows caps rows)] [--repo owner/name] [--pr owner/name#n]... [--no-cache]"
---

# pr-scan — the user's review queue in one shell call

Working directory: the workspace root. Config `.context/state/pr-review/config.json`; ledger
`.context/state/pr-review/ledger.jsonl`. The sweep is read-only on GitHub and on the ledger; its one write is `--mark`,
through `ledger-append.sh`, on the rows a brief printed (`surfaced`) and the unseen rows past `max_rows` it announced
(`announced`; `reference/answer-format.md` § NO-OP and § Template 4 hold the rule).

`pr-scan.sh --brief` does the whole tick in shell: it sweeps, renders the brief (`brief.py`, layout and column rules in
`reference/answer-format.md`) or prints the single word `NO-OP`, and with `--mark` marks exactly the rows it printed.
No model formats the queue. Three ways to run it:

- **`/pr-scan`** (default, armed with `/loop 2h /pr-scan`): the main session runs the one call itself.
- **`/pr-scan --monitor`**: a Monitor loop, for a session that is awake anyway.
- **`/pr-scan --fork`**: one tick in a Haiku fork, the old shape, kept as a fallback.

## Default: one call in the main session

Run in the foreground with a Bash timeout of 600000 (a first sweep takes 6–7 minutes; later ones reuse the enrichment of every PR whose `updatedAt` is unchanged, so a quiet tick is far shorter), the arguments other than the
mode flags appended:

```sh
bash $BATON/skills/pr-scan/pr-scan.sh --brief --mark <arguments>
```

The sweep keeps each candidate's fetched inputs in `enrich-cache.json` in the pr-review state dir, keyed by PR and `updatedAt`. An unchanged PR skips its pull and reviews calls. Four cases still call `gh`: a trivial-PR (A) row re-runs its trivial check; so does a direct/team row that failed only on transient reasons (CI, unresolved threads, a human changes-request) or that has no cached result (first seen as a sweep row); and a row you already reviewed on this head, or with your open thread, re-reads its threads. `--no-cache` forces a full enrichment.

Decide **NO-OP vs brief**: if it prints `NO-OP` and exits 0 (the summary says `new=0` **and** `pending_auto=0`, with `hidden_new=0` and `dead_new=0`: `reference/answer-format.md` § NO-OP holds the rule), answer with the single word `NO-OP` and nothing else. Then by exit code:

- `NO-OP` with exit 1: a `gh` call failed, and a failed call is not an empty queue. Run `head -20 <run>/errors.txt`
  (`out=` in the stderr summary line) and tell the user in one line.
- A brief with exit 0 or 1: show it as printed. `--mark` marked its rows, so there is no trailer to run. On exit 1 the
  brief's `**Errors**` line names the failure.
- Exit 7: the brief printed but its rows were not marked. Show it, then run the `--mark-only --run '<run>'` command
  its stderr line names, once.
- Exit 3 prints `NO-OP` (another sweep holds the lock): answer `NO-OP`. Any other exit: name it (§ The sweep) in one line.

Arm it recurring with `/loop 2h /pr-scan`; widen the interval (`/loop 4h /pr-scan`) when the queue is calm. Each tick
still wakes the session, as before: the same number of wakes as the old fork. A quiet tick costs one main-model turn
on a cold cache: the loop prompt, this skill's body (about 11 KB, read again each tick), one Bash call and its
`NO-OP` plus the stderr summary line. That replaces the 12-turn Haiku fork, and the prefix grows by those tokens, not
by a fork's return. The kit documents no session cron with a shell pre-check that skips the model turn on NO-OP, so
this is the default.

## `--monitor`: for a session that is awake anyway

A session that already keeps a `pr-watch` Monitor can watch the queue the same way. Arm it as `pr-watch` does:

```
Monitor({
  command: "bash $BATON/skills/pr-scan/pr-scan-monitor.sh <arguments>",   // always via `bash …`
  description: "review queue: one line per brief with work",
  timeout_ms: 1800000   // the harness caps every Monitor at 30 min (a larger value is silently capped)
})
```

**Re-arm on expiry = the identical call.** The loop keeps the time of its last tick in the state dir
(`.scan-monitor.stamp`), so a re-armed loop sleeps out the rest of `--every` (default 7200) instead of sweeping at once.
Cost: one billed wake per 30-minute expiry, so on a quiet session this costs more than `/loop 2h /pr-scan`.

**A single-PR watch** (`pr-review` step 8, `skills/pr-review/reference/walk.md` § 5c): `--every 1800 --pr <owner/repo>#<n>` (repeatable) sweeps only the named PRs. Both unattended gates are closed in that run (no AUTO lines), `latest` is not
repointed, the other PRs' cache entries stay, and a typed key may name an org repo outside `sweep_repos` (a foreign owner or a malformed key is exit 2). It shares `.scan-monitor.lock` with the queue loop (one loop per workspace)
but keeps its own tick stamp (`.scan-monitor.pr-<cksum>.stamp`, the checksum of its sorted `--pr` keys). A row the watch announced counts as seen in the queue: the loop marks it `surfaced`, as a full tick does.

Each tick runs `pr-scan.sh --brief`, then prints at most one line, then marks the run it announced:

| Line | What the session does |
|---|---|
| `PR QUEUE: <n> new · pending_auto=<k> [· runner_died=<d>] · errors=<e> — read the brief: cat '<run>/brief.md'` | Read that file and show it to the user as it is. The loop marks the run after this line, so its `MARK` trailer is already done. Rows on the `**AUTO-COMMENT**` line go to `pr-review`'s unattended path. |
| `PR SCAN MARK FAILED rc=<n>: … run: bash … --mark-only --run '<run>'` | The brief was announced but not marked. Run that command once. |
| `PR SCAN ERRORS: <first errors.txt line> — …` | The brief was NO-OP but a `gh` call failed. `head -20 <run>/errors.txt`, tell the user in one line. A failed call is not an empty queue. |
| `PR SCAN FAILED rc=<n>: <last line>` | The sweep did not finish (exits below). Tell the user; fix the config or ledger the line names. |
| `PR SCAN MONITOR: another pr-scan-monitor.sh already watches this queue …` | A second loop refused to start (`.scan-monitor.lock`). Keep the first. |

A NO-OP tick prints nothing. An exit 3 (another sweep holds `.scan.lock`) prints nothing, and the next tick retries.
An error line repeats only when its text changes. Stopping is `TaskStop` on the Monitor. A Monitor ends with its
session: nothing re-arms it in a successor, so re-arm it there with `/pr-scan --monitor`.

## `--fork` fallback

`/pr-scan --fork` runs one tick in a fork, so the sweep's tool output stays out of the main prefix. Spawn it, with the
arguments other than `--fork`, the bare name first (setup's workspace-level copy, with a `tools:` allow-list);
`"ai-baton:triage"` only when the Agent tool lists no bare `triage`:

```
Agent({
  subagent_type: "triage", model: "haiku",
  description: "pr-scan tick",
  prompt: "Run in the foreground with a Bash timeout of 600000: bash $BATON/skills/pr-scan/pr-scan.sh --brief <arguments>
           Return its stdout verbatim, nothing added. If stdout is empty, return the last 5 lines of stderr and the exit code."
})
```

The fork is read-only: it runs `--brief` without `--mark`, so a brief ends in a `MARK` trailer line. On `NO-OP` answer
`NO-OP`, as above. Otherwise show the brief, then run the trailer
`MARK — run: bash $BATON/skills/pr-scan/pr-scan.sh --mark-only --run '<out dir>'` verbatim as one shell command. It
names the exact run the brief came from, never `latest`, and marks that run's printed rows. A run dir marks at most
once (a `.marked` stamp), so a repeated trailer is a safe no-op.

## The sweep

`pr-scan.sh` without `--brief` prints the ranked table and a `summary:` line, for a look by hand. With `--brief` the
summary goes to stderr and the run dir also holds `brief.md` and `printed.json`.

- `new` counts the **shown** rows not surfaced before on this head with this kind (`--mark` records exactly those),
  so a follow-up or an `A` row already reported is not new again; a new head, a new author reply, or a first-time
  `A` flag is. A prio-6 row is never new: the user's own review is no reason for a brief; it only rides along when
  something else is.
- `pending_auto` counts the auto-COMMENT rows still owed a review on their head (a row `max_per_tick` deferred
  included), surfaced or not, so a deferred request wakes the tick again. Direct and team rows are taken in the order
  first surfaced (oldest first), then never-surfaced rows by the PR's `updatedAt` (oldest first, not the
  review-request time), so the cap defers the newest. A row another live session claims in its `prs.tsv`
  (`session_claims.py`, `.claimed_by`; the brief shows `lane: <session>`) is never `C`; its slot goes to the next shown
  row, while the shown rows and the `A` list stay as without the claim; a stale, ended or unreadable claim reads as no claim.
- `--limit N` caps how many candidates get *enriched* (up to 3 per-candidate `gh` calls; a cache hit makes fewer but still takes a slot); it is not a cap on rows shown
  or counted as new. `max_rows` in `config.json` trims the table (`.[:$m]` in `queue.json`: the shown rows in prio
  order, then the rows cut off; which rows make the cut is the slot order of `reference/answer-format.md` § Template 4,
  rows that need you before other rows and unseen before surfaced, not prio order alone; a `C`-eligible row that holds a `max_per_tick` slot is among the shown rows whatever
  `auto_comment.prios` holds, unless more slot holders than `max_rows` exist — the cut ones still count in
  `pending_auto`).
- Exits: 0 clean; 1 a `gh` call failed after its retry (`errors=<n>`; `retries=` counts calls that needed the second
  attempt, `failed=` the PRs dropped for it, `degraded=` rows kept with unknown review state, `?` in Humans); 2 usage
  or config; 3 another sweep holds the lock (`--brief` prints `NO-OP`); 4 the ledger is not valid JSONL; 5
  `--mark-only` found no finished run; 6 `brief.py` could not render; 7 the brief printed but `--mark` failed (the
  stderr line names the `--mark-only` command that retries it).

Column meanings: `PRIO` 1 = direct request to the user, 2 = follow-up on a PR they already reviewed (new head or
author replied), 3 = team request with no human review yet, 4 = swept PR with no human review, 5 = the rest, 6 = the
user's own review already sits on this head and nothing waits on them (`kind=done`: kept while their APPROVE /
REQUEST_CHANGES stands on an open PR, and once for a review the kit posted; it never counts as new). `!` = over the
deep threshold (`deep_lines` in `config.json`) — a `pr-review --deep` candidate. `A` = passed the
trivial-PR auto-approve gate (`.auto.eligible` in `queue.json`). `C` = eligible for the unattended auto-COMMENT path
(`.auto_comment.eligible`; a head approved under `auto_comment.approve_on_clean` — ledger `auto_approved_clean` —
leaves the queue and counts in `done=`, a later push on it comes back as `re_review`; a `shadow_approve_clean` row
alone is not done — its head leaves only through the `auto_commented` row of the COMMENT shadow posted beside it).
`STATE` = `.state_label` from `queue.json` (`row-state.py`, no `gh` call): the row's state and the brief section it
renders in. A ledger `clean_pending` on the head (the `approve_on_clean` gate refused only for checks still running)
shows as `approve pending checks (retry gate)` in New: the session runs the gate again, no new runner
(`pr-review/reference/runner.md` step 2; the gate's semantics are the `submit-review.sh` header). A ledger `uncertain` on the head with no review of ours listed (a submit that ended in exit 7) shows as `needs you (post uncertain)`, is never `C`-eligible (reason `uncertain`) and is not pending auto work; the `submit-review.sh` header says how it is settled. Ledger `post_failed` rows block the head when one is not `"transient": true` (exit 6: GitHub rejected the POST) or three are (exit 10 after a 401, 429 or rate-limit 403; fewer leave the head eligible for a later tick), with no review of ours listed (`row-state.py` 5d is the rule): it shows as `needs you (post failed)`, is neither `A`- nor `C`-eligible (reason `post failed`, or `post failed 3 times (transient)`) and is not pending auto work. A person clears it by posting from the interactive walk (the posted row wins); a new head starts clean. A `held` head is not `A`-eligible either (reason `held on this head`). Each status binds its own head only.

## Answer

The brief is `brief.py`'s output, shown as it is: five sections (**Needs you** · **New — not started** · **Handled this
tick** · **Follow-up — manual** · **Watching**), then the `**Auto**`, `**AUTO-COMMENT**` and `**Next**` lines. Template,
column rules and a worked example: `reference/answer-format.md`. `Why now` is fact from the data, never an opinion on
the PR's value; nobody reads PR bodies or diffs here — that is `pr-review`'s job. The `**Auto**` and
`**AUTO-COMMENT**` lines repeat the gate's facts only; the decision belongs to the main session.

## Trivial-PR auto-approve

Rows flagged `A` follow the one contract in `pr-review/reference/auto-approve.md` (gate, modes, ledger, fallback).

## Unattended auto-COMMENT (opt-in — off by default)

Rows flagged `C` follow one contract: the pre-filter in `reference/auto-paths.md` § Unattended auto-COMMENT, and what
the main session does with an eligible row in `pr-review/SKILL.md` § Unattended auto-COMMENT path. The brief only
reports eligibility in the `**AUTO-COMMENT**` line; the scan never spawns a runner or decides anything.

## Skip / tune (the user's call, main session executes)

- Skip a PR for its current head: `printf '%s\n' '{"repo":"<o/r>","pr":<n>,"head":"<sha>","status":"skipped","ts":"<iso utc>"}' | bash $BATON/skills/pr-review/scripts/ledger-append.sh "${PR_REVIEW_HOME:-$(python3 $BATON/context-db/bin/kit_profile.py context)/state/pr-review}/ledger.jsonl"` (the sweep's own ledger path, one locked writer, never a bare `>>`; exit 0 appended, 1 bad JSON and nothing written, 3 lock busy so retry, 4 directory or write failure).
- Change repos, freshness window, bot list, or row cap: edit `.context/state/pr-review/config.json`.
- Change the cadence: `/loop 4h /pr-scan`, or re-arm the Monitor with `--every <seconds>` (`--every 14400` for 4 hours).
