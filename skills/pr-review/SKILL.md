---
name: pr-review
description: "Reviews another's PR as the user: snapshot, trap KB, Opus pass, walks findings, posts one review, replies in threads, writes notes back to the KB and self-assessment; a trivial PR auto-approves via Sonnet. Use when reviewing a PR pr-scan surfaces or the user names; the user's own only on their explicit ask."
metadata:
  version: "80"
  updated: "2026-12-06"
  reviewed: "2026-11-04"
  facts: "systems.jira,systems.datalake,systems.slack,tracker.mcp_tools.search,datalake.mcp_tools.probe"
argument-hint: "<owner/repo> <pr> [--deep] [--post] [--dive-all] [--local] [--self]"
---

# pr-review — review a PR, post it as the user, grow the repo KB

The user is the reviewer of record: everything posted carries their name. The model drafts, verifies and proposes; **the user
walks every finding before anything is posted** (step 5, the Post / Deep dive / Body only / Skip rhythm of
`notion-page-review`). `--post` (or "review and post") skips that gate for a COMMENT with no STOP finding; APPROVE /
REQUEST_CHANGES are always the user's explicit call.

References in `reference/`: `runner.md` (where each step runs, spawn, return), `walk.md` (steps 5–7 in full), `scope.md`
(classes, event policy, follow-up ledger; severity is `agents/review-runner.md` step 3), `review-writing.md`, `slop.md`,
`verify.md`, `stakeholder-impact.md`, `kb-writeback.md`, `auto-approve.md`. State: `.context/state/pr-review/` (config, ledger,
`.submitted/`; override with `PR_REVIEW_HOME`). GitHub facts (login, `github.org`, `github.bots`) come from the env store via
`kit_profile.py review-facts`, never from `config.json`. **Environment gates:** a step whose `systems.<x>` flag is false
(`systems on: …` in the resolved-profile block, else `kit_profile.py get systems.<x>`) is skipped with one `n/a` line in the
overview — never a substitute.

## 0. Coordinate *(main session)*

`python3 $BATON/context-db/bin/session_claims.py who <owner/repo>#<n>` prints the live session that claimed the PR (an `author`
or `review` row of its `prs.tsv`; a session with no heartbeat for 12 h holds nothing), or nothing. Nothing or a non-zero exit →
also `grep -n "<repo>" .context/SESSION_INDEX.md` (prose lanes, until every session writes claims); a grep that fails (missing
file, an exit above 1) is "unknown: ask", never "free"; no other lane on the PR there → the PR is free: claim it
(`session-register … CLAIM=<owner/repo>#<n>:review`) and go on; once the review is posted, release it
(`CLAIM=<owner/repo>#<n>:none`). A name other than your own → agree ownership with one `SendMessage` before posting; two names →
that is the collision, one message to settle it. Parallel reads are fine; two reviews on one PR are not.

**0b. Preflight** *(main session)* — after step 0, before the spawn: `bash $BATON/skills/pr-review/scripts/preflight.sh
<owner/repo> <pr>` prints one `preflight:` line (read-only). Exit 0 and `flags=none` → go on; else `reference/walk.md` § 0b (one
question; a Skip releases the claim).

## 1–4. Snapshot, trap KB, review pass, verification *(`review-runner` child)*

Spawn `Agent(subagent_type: "review-runner")` — prompt, budget and return contract: `reference/runner.md` (a `follow_up`
re-review fetches first: § Delta re-review). The steps themselves (bundle, mode, trap KB, review rules, tickets, review pass,
`--deep` lenses, verification, stakeholder impact) live only in `$BATON/agents/review-runner.md` § Contract. It writes
`$CTX/triage.json` and returns the overview plus `CTX:` / `NEEDS` / `NOTE:` lines. The main session never opens
`$CTX/diff.patch`, `files.json`, `reviews.json` or `threads.json` (that is a deep dive). `--local` (runner.md § `--local`) runs
steps 1–4 in-session, only in a session that exists for this one review.

## 5. Walk every finding with the user *(main session)*

Print the runner's returned block verbatim as the 5a overview (after a compaction, rebuilt as `reference/walk.md` § 5a says),
then one `AskUserQuestion` per 4 findings — Post · Deep dive · Body only · Skip; free text = rewrite, re-presented as `vN`.
`--dive-all` / `walk.auto_dive`: deep dives before the walk, `reference/walk.md` § 5b. Write the decisions into `triage.json`
after every batch (`post | body | skip | ff | null`); never post mid-loop. Close with one question on the event and the full
body draft, kept in `walk.json`. Template, options, the schema and rules: `reference/walk.md` § 5.

## 6. Post exactly one review *(main session)*

`scripts/post.sh $CTX --interactive` (builds `request.json` from the walk, previews) → one `AskUserQuestion` (**Submit** ·
**Abort**) → `post.sh $CTX --interactive --confirm <digest>` (submits, then step 8). The refusals and exit codes are the
`scripts/submit-review.sh` header, the one list (a closed PR, a moved head, a digest mismatch, a path outside the diff, an
anchor outside its file's patch, a request the preview cannot show in full, a lint-exempt path not in GitHub's file list, a
repeat submit, among others; `post.sh`'s own codes 12-15 are its header); its `pr-review:v1` marker sets the next run's mode.
Details: `reference/walk.md` § 6.

## 7. Thread replies (follow_up / replies_only) *(main session)*
Same loop as 5 over `$CTX/replies.draft.json` (the runner's thread drafts), decisions in `$CTX/replies.json` (with the head it was drafted on; one without a head is re-drafted, never posted), preview and submit
via `reply-threads.sh`; never resolve a thread we did not open. Details: `reference/walk.md` § 7.

## 8. Flush — the review is not done until the KB grew *(main session)*

After a post or shadow decision `post.sh` writes item 1's bullets (`$CTX/kb.json`) and marks, item 2's row and item 3's line,
never an archive move; what it could not write it prints (exit 12), and those are written by hand as below.

1. **KB write-back** via `ctx_str_replace` / `ctx_insert` to `.context/pr-reviews/<repo>.md` (create with `make -C
   $BATON/context-db new TYPE=pr-review DOMAIN=pr-reviews SLUG=<repo> TITLE="<org>/<repo> — PR review knowledge"`), from
   `triage.json` `evidence` + the walk decisions. For each trap in `$CTX/traps.json` whose result is `hit`, set its last hit
   mark (`[last hit: #<pr>, <date>]`) to this PR and date: `post.sh` does it when the hit names exactly one bullet by its bold
   rule, and its line counts the hits it left unmarked. Bullet format, `[paths:]` and `[keep]` tags, dedupe, the 30KB archive
   move (a step a person runs): `reference/kb-writeback.md`.
2. The review's record is one ledger row, `status: kb_flush`, with `traps_hit` and `kb_added` (`post.sh` appends it through
   `ledger-append.sh`); the KB file gets no per-PR line.
3. One evidence-linked bullet in `.context/self-assessment/inbox/YYYY-Wnn--pr-reviews.md` (PR link, author, notable findings,
   outcome). Items 1 and 3 write through the ctx tools (`ctx_str_replace` / `ctx_insert` / `ctx_create`); a direct
   `Write`/`Edit` of a `.context/` doc is denied.
4. A fast follow that needs a ticket → offer `ticket-open` (the backlog convention `environment.md` § Rules names, if any);
   never assign it. **Re-review watch** (`pr-scan-monitor.sh --pr`): after a COMMENT or REQUEST_CHANGES with a posted finding, offer it once; `reference/walk.md` § 5c holds the rest.

## `--self` — review your own PR and fix the findings *(main session)*
The PR must be the user's own (`gh pr view` author = the review login). If it is not, `--self` refuses with one line and
says to run a normal review (no `--self`). Steps 0-4 run as above, with these differences: `own-pr` and `draft` in the
`preflight:` line are expected, not flags (no § 0b question), and the authoring session's own claim on the PR is not a
collision; the claim is released at the end of the run, not at a post.
Step 5 becomes a fix list: one `AskUserQuestion` per 4 findings, **Fix** · **Deep dive** · **Skip**. A Fix is applied only in
the checkout of the PR's head branch (found, else made as a worktree), in the working tree: no commit, no push. If that
checkout's `HEAD` differs from the reviewed head, nothing is applied: the user re-runs `--self`.
The session never calls `submit-review.sh` or `reply-threads.sh` and posts nothing (steps 6-7 do not run). Step 8's flush runs
as above, minus the `kb_flush` row and minus the `ticket-open` offer in item 4 unless the user asks for it. The run ends with
one ledger row through `scripts/ledger-append.sh`:
`{"status":"self_reviewed","repo","pr","head","ts","fixed","skipped"}`, with `fixed` and `skipped` the counts of the fix list's
Fix and Skip answers; `pr-scan.sh` reads it as no decision on the head.

## Auto-approve path for trivial PRs *(`auto-runner` + main session)*
Docs-only PRs and dependency patch bumps that pass `scripts/trivial-check.py` skip steps 3–5 (`pr-scan` flags them `A`). The
whole contract: `reference/auto-approve.md`.

## Unattended auto-COMMENT path for direct review requests *(`review-runner` + main session; opt-in)*

For PRs `pr-scan` flags `C` (`auto_comment` in `config.json`, `mode` off by default): steps 1–4 run unchanged, only the walk and
the Submit prompt are skipped, and only for a `COMMENT` with no STOP finding — or an `APPROVE` on a clean sheet when
`auto_comment.approve_on_clean` is `live` (`shadow` posts the COMMENT and ledgers the verdict). Clean-sheet definition: the
header of `scripts/submit-review.sh`; spawn, `on_stop`, modes, logging, kill switch: `reference/runner.md` § `--unattended`.

**The user's own PRs** never arrive as `C` rows (`pr-scan` excludes them) and the submit refuses them (exit 8) — except when the
user explicitly asked for reviews of their own PRs (a lane told to review every PR of one epic, theirs included): then the
session names each own PR itself (`<owner/repo> <pr>`), runs steps 1–4 as above and exports `PR_REVIEW_ALLOW_OWN=1` for that
lane's `submit-review.sh` calls, which admit a `COMMENT` only (never APPROVE or REQUEST_CHANGES; `docs/env-vars.md`). Never set
it from config, or for a lane the user did not point at their own PRs.

## Not in scope
Our own PRs (`pr-open`, `pr-watch`, `pr-event-brief`) beyond the opt-in COMMENT above and `--self`; merging (`pr-merge.sh` in `pr-watch`);
re-requesting the `github.review_bot`; review asks — Slack drafts only where `systems.slack` (`pr-open`); unattended
REQUEST_CHANGES.
