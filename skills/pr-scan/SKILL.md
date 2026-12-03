---
name: pr-scan
description: "Sweep for the review queue: direct and CODEOWNERS team requests, then open PRs minus bots, drafts and seen heads. A script renders the <=8-row brief or NO-OP; a Monitor wakes the session only when there is work; hand a row to `pr-review`. Use when sweeping the review queue, or to arm the 2-hour queue watch (`/pr-scan`; `/pr-scan --fork` where no Monitor exists)."
metadata:
  version: "31"
  updated: "2026-12-02"
  reviewed: "2026-11-04"
  facts: "github.display_names"
argument-hint: "[--fork] [--every SECONDS] [--days N] [--limit N (enrich cap, not row count — max_rows caps rows)] [--repo owner/name]"
---

# pr-scan — the user's review queue, woken only on work

Working directory: the workspace root. Config `.context/state/pr-review/config.json`; ledger
`.context/state/pr-review/ledger.jsonl`. The sweep is read-only on GitHub and on the ledger; its one write is marking
the rows a brief printed (`surfaced` rows through `ledger-append.sh`).

`pr-scan.sh --brief` does the whole tick in shell: it sweeps, renders the brief (`brief.py`, layout and column rules in
`reference/answer-format.md`) or prints the single word `NO-OP`, and with `--mark` marks exactly the rows it printed.
No model formats the queue, so a quiet tick costs no model turn. Two ways to run it on a cadence:

- **The Monitor** (default, `/pr-scan`): a shell loop runs the tick every 2 hours and prints one line only when the
  brief has work. The session wakes on that line alone.
- **`--fork`** (`/pr-scan --fork`): for a host without a session-long Monitor. One tick in a Haiku fork, armed with
  `/loop 2h /pr-scan --fork`; every tick wakes the session.

## Arm the Monitor (default)

`/pr-scan` with no `--fork` arms one Monitor; the remaining arguments (`--every`, `--days`, `--limit`, `--repo`) go
into its command:

```
Monitor({
  command: "bash $BATON/skills/pr-scan/pr-scan-monitor.sh <arguments>",   // always via `bash …`
  description: "review queue: one line per brief with work, every 2h",
  persistent: true   // runs until the session ends or TaskStop; never re-armed on a timer
})
```

The first tick runs at once, then one every `--every` seconds (default 7200). Each tick runs
`pr-scan.sh --brief --mark` and prints at most one line:

| Line | What the session does |
|---|---|
| `PR QUEUE: <n> new · pending_auto=<k> · errors=<e> — read the brief: cat '<run>/brief.md'` | Read that file and show it to the user as it is. Its rows are marked already: there is no `MARK` trailer to run. `C` rows go to `pr-review`'s unattended path. |
| `PR SCAN ERRORS: <first errors.txt line> — …` | The brief was NO-OP but a `gh` call failed. `head -20 <run>/errors.txt`, tell the user in one line. A failed call is not an empty queue. |
| `PR SCAN FAILED rc=<n>: <last line>` | The sweep did not finish (exits below). Tell the user; fix the config or ledger the line names. |

A NO-OP tick prints nothing. An exit 3 (another sweep holds the lock) prints nothing, and the next tick retries. An error
line repeats only when its text changes. One Monitor per workspace: the sweep's `.scan.lock` refuses a second one,
and the ledger is shared state. Stopping is `TaskStop` on the Monitor; the ledger keeps state across sessions. A
Monitor ends with its session, like a `/loop`: re-arm it with `/pr-scan` in the next session.

A host whose Monitor has no `persistent` mode caps each Monitor at 30 minutes, and every expiry is a billed wake-up. That
costs more than a 2-hour loop, so use `--fork` there.

## `--fork` fallback (hosts without a session-long Monitor)

`/pr-scan --fork` runs one tick in a fork, so the sweep's 3–4 minutes and its tool output stay out of the main
prefix. Spawn it, with the arguments other than `--fork`:

```
Agent({
  subagent_type: "triage", model: "haiku",
  description: "pr-scan tick",
  prompt: "Run in the foreground with a Bash timeout of 300000: bash $BATON/skills/pr-scan/pr-scan.sh --brief <arguments>
           Return its stdout verbatim, nothing added. If stdout is empty, return the last 5 lines of stderr and the exit code."
})
```

The fork is read-only: it runs `--brief` without `--mark`, so a brief ends in a `MARK` trailer line.

Decide **NO-OP vs brief**: if the fork returns `NO-OP` (the summary says `new=0` **and** `pending_auto=0`), answer with the single word `NO-OP` and nothing else. Otherwise show the brief as it is, then run the trailer
`MARK — run: bash $BATON/skills/pr-scan/pr-scan.sh --mark-only --run '<out dir>'` verbatim as one shell command. It
names the exact run the brief came from, never `latest`, and marks that run's printed rows. A run dir marks at most
once (a `.marked` stamp), so a repeated trailer is a safe no-op.

Arm it recurring with `/loop 2h /pr-scan --fork`; widen the interval (`/loop 4h /pr-scan --fork`) when the queue is calm.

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
  review-request time), so the cap defers the newest.
- `--limit N` caps how many candidates get *enriched* (the 3 per-candidate `gh` calls); it is not a cap on rows shown
  or counted as new. `max_rows` in `config.json` trims the table (`.[:$m]` in `queue.json`: the shown rows in prio
  order, then the rows cut off; a `C`-eligible row that holds a `max_per_tick` slot is among the shown rows whatever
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
(`pr-review/reference/runner.md` 2a).

## Answer

The brief is `brief.py`'s output, shown as it is: five sections (**Needs you** · **New — not started** · **Handled this
tick** · **Follow-up — manual** · **Watching**), then the `**Auto**`, `**AUTO-COMMENT**` and `**Next**` lines. Template,
column rules and a worked example: `reference/answer-format.md`. `Why now` is fact from the data, never an opinion on
the PR's value; nobody reads PR bodies or diffs here — that is `pr-review`'s job. The `**Auto**` and
`**AUTO-COMMENT**` lines repeat the gate's facts only; the decision belongs to the main session.

## Trivial-PR auto-approve

Rows flagged `A` follow the one contract in `pr-review/reference/auto-approve.md` (gate, modes, ledger, fallback).

## Unattended auto-COMMENT (opt-in — off by default)

Rows the sweep flags `C` (config block `auto_comment` in `config.json`) are eligible for `pr-review`'s unattended
auto-COMMENT path — a deterministic, gh-call-free pre-filter computed inline in `pr-scan.sh`. The brief only reports
eligibility in the `**AUTO-COMMENT**` line — the scan never spawns a runner or decides anything.
Full pre-filter rules: `reference/auto-paths.md` § Unattended auto-COMMENT; the full contract (what the main
session does with an eligible row, the `on_stop` policy, the ledger status): `pr-review/SKILL.md` § Unattended
auto-COMMENT path for direct review requests.

## Skip / tune (the user's call, main session executes)

- Skip a PR for its current head: append `{"repo":"<org>/x","pr":N,"head":"<sha>","status":"skipped","ts":"…"}` to the ledger.
- Change repos, freshness window, bot list, or row cap: edit `.context/state/pr-review/config.json`.
- Change the cadence: re-arm the Monitor with `--every <seconds>` (e.g. `--every 14400` for 4 hours).
