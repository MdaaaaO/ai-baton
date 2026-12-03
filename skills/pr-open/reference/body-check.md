# The body check — one script, before create and after every own push

`pr_body_check.py <file> [--pr <o>/<r> <n>] [--tracker-kind <kind>] [--allow-failed]` prints one block: `OK <rule>` / `FIX <rule>`
lines, then the `LENGTH:` line. Exit **0** ok, **3** fix first, **2** could not check. On a file it runs the
operator-brief, `## Verified` and length checks plus two rules: the footer is the last line that is not a comment,
and a `Closes #<n>`/`Refs #<n>` line exists where `tracker.kind` is `github`. With `--pr` it adds the diagram marker
check (`diagram-plan.py --check`), at least one label, at most one `Head:` line in `## Verified` (two or more → `FIX HEAD`; none, as in `verified.md` shapes 2 and 3, means no stale comparison), and that `Head:` against the PR's head (`STALE
<old> → <new>`; a 7-to-40-char sha in either case matches by prefix). An operator-brief warning is a refusal here, though `operator_brief.py` itself only warns. FOOTER is skipped (`OK FOOTER (no session footer)`) when no session is registered, `kit_profile.py footer` being empty; an absent `tracker.kind` (exit 1) means no tracker and no CLOSES rule, only another failure is exit 2. Before create pass `--repo <o>/<r>` so the length budget override applies. The `LENGTH:` and `LINT:` lines are warnings; every other line must be clean before step 8.

`--allow-failed` (passed to `verified.py check`) is for the draft of a PR whose own verify command failed; with `--pr` it is refused (exit 2). Exit 2 also covers a failed `gh` call and an unreadable `tracker.kind`; a refusal (3) wins over it.

**After every push this session makes** (a fix, a merge of `origin/main`, a review round) run, in the same turn:
`verified.py run` for the new head, paste its block, then `pr_body_check.py <file> --pr <o>/<r> <n>`, then update the
body. The `pr-watch` head-move event is the reminder for someone else's push only: with `PR_WATCH_WORKTREE` set
the session's own push prints no event.
