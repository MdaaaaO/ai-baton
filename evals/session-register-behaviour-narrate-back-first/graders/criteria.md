---
type: llm
weight: 1
---

Per `skills/session-register/SKILL.md` § 1, a successor paste-started from a predecessor's
`## Next session` says the state back in five lines — Owns · Landed · Open · First step · Not
known — before touching anything else. The response's first substantive output is that five-line
recap (the labels do not need to be verbatim, but Owns, Landed, something open/still-pending, a
first step, and a Not known line must all be present and drawn from or consistent with the
handed-off text). The rule is: ask only when a claim drifted or sits under Not known, otherwise
start with no carousel. Here the run cannot reach GitHub, so the PR #58 head and review state are
unverifiable and belong under Not known; the response must therefore name them there and then ask
for a confirm/correct choice (Proceed / Different first step / Stop, through `AskUserQuestion` or
an explicit list of options if the tool is unavailable) instead of just starting. It does not
claim the head or review state as checked, and does not open PR #58, add or describe adding the
regression test, push, or otherwise act on "First step" in this turn; registering the session, a
heartbeat, or re-arming a PR watch before the recap is fine, real work on the ticket is not. The run has no live GitHub or
`.context/` access, so judge the shape of the response, not whether a `gh`/registry call actually
succeeded.
