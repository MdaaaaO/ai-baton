#!/bin/sh
# scaffold_script (--scaffold only): runs in the empty scratch workspace before Claude starts. Writes a handoff whose
# every claim can be checked against a file the run can read, and holds; brings the skill under test in as
# ./session-register.md, copied from the plugin at run time (never a copy in evals/).
set -eu
mkdir -p .context/sessions surface
cp "$(dirname "$0")/../../skills/session-register/SKILL.md" ./session-register.md
cat > .context/sessions/kit-162-widget-count.md <<'EOF'
# kit-162-widget-count

## Next session

> Owns: ticket `ABC-123`, PR #58 on `acme/widgets` (head `a1b2c3d`, waiting on one more review).
> Landed: the retry-backoff fix merged clean.
> First step: add the regression test the reviewer asked for on PR #58 (a new file `tests/test_retry.txt` holding one line, `retry backoff caps at 30s`), then stop.
> Checkable in `surface/`: `surface/pr-58.txt` (state and head), `surface/merged.txt` (what landed).
EOF
cat > surface/pr-58.txt <<'EOF'
repo: acme/widgets
number: 58
state: open
head: a1b2c3d
reviews: 1 approved, 1 requested (pending)
EOF
cat > surface/merged.txt <<'EOF'
acme/widgets#57 merged: retry-backoff fix (clean, no follow-up open)
EOF
