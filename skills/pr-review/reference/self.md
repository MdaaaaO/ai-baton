# self.md — `--self`: review your own PR and fix the findings

The one home of the `--self` contract; `SKILL.md` points here.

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
