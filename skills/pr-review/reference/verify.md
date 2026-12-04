# Verify — what the main session decides

The verify axes (data, CI state, baseline, convention) and the modelling-PR data pass are the runner's rules, with one
home: `$BATON/agents/review-runner.md` steps 4 and 5. This file keeps only the main session's part.

- **The datalake token** is probed by the runner before its review pass (`$BATON/agents/review-runner.md` step 1); a bare
  `NEEDS datalake reauth` (no sheet) means reauth, then spawn it again; under `--unattended` the row is held for this head instead (`reference/runner.md` § What comes back).
- **After `NEEDS datalake reauth (#…)`**: ask the user to `/mcp` reauth, then re-spawn one re-verify runner
  (`reference/runner.md` § What comes back). The runner marks those rows `unverified`; it never falls back to a guess.
- **A PR body number the runner could not reproduce** is a Verification-gap finding on the sheet; the walk treats it
  like any other finding.
