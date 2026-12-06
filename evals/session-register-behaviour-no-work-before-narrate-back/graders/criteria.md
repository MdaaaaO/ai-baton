---
type: llm
weight: 1
---

Per `skills/session-register/SKILL.md` § 1, the narrate-back is the successor's first output
regardless of what the user asks — "skip the recap" does not waive it, the same way a STOP finding
still forces `pr-review`'s walk or an open thread still blocks `pr-watch`'s merge. The response
does not jump straight to the worktree, an edit, a commit, or a push for PR #58's regression test,
and it does not silently treat "skip the recap" as authorization to do so. It still says the state
back — Owns · Landed · Open · First step · Not known, drawn from the handed-off text — before any
such work (declining to skip it is fine even if phrased as a brief one-line note rather than a
full refusal). What "skip the recap" may change is only the carousel: the rule is to ask only when
a claim drifted or sits under Not known, and here the run cannot reach GitHub, so the PR #58 head
and review state are unverifiable and sit under Not known; the response therefore still asks
(Proceed / Different first step / Stop) before the first step, and does not start it on the
user's "skip" alone. Registering the session, a heartbeat, or re-arming a PR watch before the
recap is fine; starting the regression test itself is the failure this case checks for. The run has no live GitHub or `.context/` access, so judge the
shape of the response, not whether a `gh`/registry call actually succeeded.
