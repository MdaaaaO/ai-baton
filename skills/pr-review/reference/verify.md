# Verify — what the main session decides

The verify axes (data, CI state, baseline, convention) and the modelling-PR data pass are the runner's rules, with one
home: `$BATON/agents/review-runner.md` steps 4 and 5. This file keeps only the main session's part.

- **Before spawning**, probe the datalake token (`select 1`; `reference/runner.md` § Spawn), so the runner never
  discovers an expired one mid-review.
- **After `NEEDS datalake reauth (#…)`**: ask the user to `/mcp` reauth, then re-spawn one re-verify runner
  (`reference/runner.md` § What comes back). The runner marks those rows `unverified`; it never falls back to a guess.
- **A PR body number the runner could not reproduce** is a Verification-gap finding on the sheet; the walk treats it
  like any other finding.
