# self.md — `--self`: review your own PR and fix the findings

The one home of the `--self` contract; `SKILL.md` points here.

The PR must be the user's own (`gh pr view` author = the review login). If it is not, `--self` refuses with one line and
says to run a normal review (no `--self`). Steps 0-4 run as in `SKILL.md`, with these differences: `own-pr` and `draft` in the
`preflight:` line are expected, not flags (no § 0b question), and the authoring session's own claim on the PR is not a
collision. A session that holds the PR's `author` claim takes no `:review` claim and releases none (`write_claims` keeps one row per PR, so a
`:review` or `:none` row would wipe the author row); any other session claims `:review` at step 0 and releases it at the end of the run, since no post releases it.
Step 5 becomes a fix list: one `AskUserQuestion` per 4 findings, **Fix** · **Deep dive** · **Skip**. A Fix is applied only in
the checkout of the PR's head branch (found, else made as a worktree), in the working tree: no commit, no push. If that
checkout's `HEAD` differs from the reviewed head, nothing is applied: the user re-runs `--self`.
The session never calls `submit-review.sh` or `reply-threads.sh` and posts nothing (steps 6-7 do not run). Step 8 of `SKILL.md`
runs without `post.sh`, so items 1 (the KB write-back, with no trap marks) and 3 (the self-assessment bullet) are written by hand; item 2's
`kb_flush` row is not written (the `self_reviewed` row below is the record) and item 4's `ticket-open` offer is skipped unless the user asks for it. The run ends with
one ledger row through `scripts/ledger-append.sh`:
`{"status":"self_reviewed","repo","pr","head","ts","fixed","skipped"}`, with `fixed` and `skipped` the counts of the fix list's
Fix and Skip answers; `pr-scan.sh` reads it as no decision on the head.
