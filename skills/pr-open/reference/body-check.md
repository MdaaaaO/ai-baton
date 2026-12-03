# The body check — one script, before create and after every own push

`pr_body_check.py <file> [--pr <o>/<r> <n>] [--tracker-kind <kind>]` prints one block: `OK <rule>` / `FIX <rule>`
lines, then the `LENGTH:` line. Exit **0** ok, **3** fix first, **2** could not check. On a file it runs the
operator-brief, `## Verified` and length checks plus two rules: the footer is the last line that is not a comment,
and a `Closes #<n>`/`Refs #<n>` line exists where `tracker.kind` is `github`. With `--pr` it adds the diagram marker
check (`diagram-plan.py --check`), at least one label, and the `## Verified` `Head:` against the PR's head (`STALE
<old> → <new>`). The `LENGTH:` and `LINT:` lines are warnings; every other line must be clean before step 8.

**After every push this session makes** (a fix, a merge of `origin/main`, a review round) run, in the same turn:
`verified.py run` for the new head, paste its block, then `pr_body_check.py <file> --pr <o>/<r> <n>`, then update the
body. The `pr-watch` head-move event is the reminder for someone else's push only: with `PR_WATCH_WORKTREE` set
the session's own push prints no event.
