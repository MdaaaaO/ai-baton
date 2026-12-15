# pr-scan — auto-approve and auto-COMMENT detail

Loaded from `SKILL.md`. Each section below is the full text moved out of the body section it backs.

## Trivial-PR auto-approve

The contract lives in one place: `pr-review/reference/auto-approve.md`.

## Unattended auto-COMMENT (owner-decision scope, opt-in — off by default)

Rows the sweep flags `C` (config block `auto_comment` in `config.json`: `mode` off/shadow/live, `prios` — direct
requests (`[1]`) by default, `max_per_tick`) are eligible for `pr-review`'s unattended auto-COMMENT path — a
deterministic, gh-call-free pre-filter computed inline in `pr-scan.sh` alongside each row (prio in `prios`, `kind`
not `follow_up`, author not a bot, not claimed by another live session (`prs.tsv`, `session_claims.py`; its slot passes to the next shown row, never to a hidden one), capped at `max_per_tick` rows, taken oldest-first-surfaced so a deferred request leads the next tick (never-surfaced rows follow, by the PR's `updatedAt`, oldest first — not by when the review was requested); the summary's `pending_auto` counts the rows still owed, and a tick with `pending_auto` above 0 is never NO-OP; the full rule is `answer-format.md` § NO-OP). A runner is dead when `auto_comment.dead_runner_ticks` (default 3) `handed` ledger rows stand on a head (`--mark` writes one per printed C-eligible row, never for a row the cut hid) with no other ledger status since AND the first of them is `auto_comment.dead_runner_minutes` (default 60) old by its `ts` (a missing or unreadable `ts` is never dead); a tick that handed nothing neither adds nor resets. Such a row takes no slot, reads `needs you (runner died)`, and the sweep where it turns so is a brief (never NO-OP) that `--mark` and the monitor record once as a `runner_dead` ledger row. A ledger status on that head, or a new head, clears the count. A direct re-request on a PR already reviewed
(`kind=re_review`) is excluded by default — the prior review's prio alone does not carry a re-request onto the
trailer; `auto_comment.include_re_review: true` opts it back in, to the full `review-runner` only: the `delta-runner` close-out of a re-review (`pr-review/reference/runner.md` § Delta re-review) is attended and never runs on this path. The sweep only computes and reports eligibility
in the `**AUTO-COMMENT**` trailer — it never spawns a runner or decides anything; the full contract (what the main
session does with an eligible row, the `on_stop` policy, the ledger status) is `pr-review/SKILL.md` § Unattended
auto-COMMENT path for direct review requests.
