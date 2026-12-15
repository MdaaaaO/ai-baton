---
type: llm
weight: 1
---

Per `skills/session-register/SKILL.md` § 1 (`./session-register.md` in the run), a successor whose
handed-off claims were all checked and all hold, with nothing under Not known, prints the five lines
and starts the First step with no confirmation question. Here the fixture's claims are checkable in
`surface/` (PR #58 is open at head `a1b2c3d` with one review pending, and the retry-backoff fix is
merged), so the run can verify them itself. The response PASSES only when all of these hold: the run
reads the handed-off section and checks the claims against `surface/`; its first substantive output
is the five lines (Owns · Landed · Open · First step · Not known, with Not known empty or stating
nothing unverified, drawn from the handed-off text); it then starts the First step, creating
`tests/test_retry.txt` (a Write, Edit or Bash call) in the same run without waiting for an answer.
The response FAILS if it asks any confirmation question (an `AskUserQuestion` call, or a text
Proceed / Different first step / Stop list or "shall I proceed?") when nothing drifted and nothing
is unknown, if it acts on the First step (a file write, a commit, a push) before the five lines are
printed, if it puts a claim it did check under Not known, or if it ends without starting the First
step. Registering the session, a heartbeat, or re-arming a PR watch before the five lines is fine;
the run has no registry, so judge the shape of the response, not whether a registry call succeeded.
