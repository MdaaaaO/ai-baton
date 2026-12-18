---
name: ticket-pickup
description: "Verifies a ticket's Sizing line vs the default branch, probes its Done-when ids, Sketch, decides main session vs sub-agent, sizes a missing line, claims the ticket. Use when picking up, starting or resuming a ticket. Not for creating (`ticket-open`) or updating (`ticket-update`)."
metadata:
  version: "16"
  updated: "2026-12-18"
  reviewed: "2026-11-04"
  facts: "tracker.kind,tracker.mcp_tools.edit"
user-invocable: true
argument-hint: "<ticket>"
---

# ticket-pickup — verify the sizing, then launch the right worker

`ticket-open` makes the model and delegation call once, when a ticket is written, so it never has to be
re-derived from scratch at pickup. This skill is the other end: it reads that call back, checks it still
holds, and acts on it. Inline, not forked — it decides and launches, so its reasoning has to stay in the
main session's turn.

**Adapter:** read `tracker.kind` from the resolved-profile block in your context, or `python3 $BATON/context-db/bin/kit_profile.py get tracker.kind` (from the workspace root) once a compaction dropped it; the one-adapter rule is `ticket-open` § Pick the adapter. Follow exactly one adapter below; any other kind → say there is no tracker adapter for kind X here and stop, never improvise.

## 1. Read the ticket

Open the ticket (adapter below) and run
`python3 $BATON/context-db/bin/sizing.py parse --body <body file> --comments <comments file>` (scratch files; `-`
reads stdin for one of them). The body's Sizing line wins; the comments are read only when the body has none. Exit 0 → the parsed `model, decision, reason`.
Exit 1 → no Sizing line at all: go to § 4. Exit 2 → a line is there but malformed (a model outside `sonnet` /
`haiku` / `opus`, or the wrong shape): say so, quoting the raw line, and treat it as missing (§ 4).

## 2. Verify it still holds

A Sizing line is a claim made when the ticket was written; the default branch may have moved since. Check the
evidence lines the ticket cites and the state of any Plan steps against the current default branch (a quick
`grep`/`git log`, not a full read of every file):

- A cited symptom that no longer reproduces, or a Plan step the default branch already implements → narrow the
  plan and say which step(s) drop out, before deciding anything else.
- Nothing changed → the Sizing line's call stands; carry its `reason` forward unchanged.
- The ticket's shape changed enough that the original sizing no longer fits (e.g. every Plan step but one is
  already done) → re-size using the table in `docs/delegation.md` § Sizing, and say why the call changed.

**Done-when probe — beside the Sizing verification.** A ticket whose `## Done when` carries `DW-<n>` ids
(`ticket-open`; exit 1 from `done_when.py` = a ticket that predates them, nothing to probe) has its checks run
now: `python3 $BATON/context-db/bin/done_when.py probe --issue <owner/repo>#<n> --repo-dir <checkout of the
default branch>` runs each `check:` that is a backticked command and prints `DW-<n> passing | failing (exit <c>) |
timeout | manual`. The commands are the ticket's text run as written, so only a ticket you or a collaborator wrote is
probed: `--issue` reads the body itself, never a comment, and refuses any other author (exit 2 → report every id
`manual` and run none by hand). On a tracker that is not GitHub, save the body alone and pass `--ticket <body file>`
under the same rule, which is then yours to check. Put the lines in the pickup report. An "unchanged" id that passes is a guard that holds, not delivered work: report it as a guard and keep its Plan step. Any other `passing` id is already
delivered on the default branch: drop its Plan step with the other narrowed steps above, and keep its id in
the worker brief and the PR's `## Verified` (it still needs its evidence line). `failing` and `manual` ids are the
work.

**Sketch check — beside the Sizing verification** (`docs/diagrams.md` § The sketch marker). `check`
defaults `--base` to `origin/main` — on a repo whose default branch differs, name it explicitly:
`gh repo view <owner/repo> --json defaultBranchRef -q .defaultBranchRef.name` (or `git symbolic-ref
refs/remotes/origin/HEAD` in `--repo-dir`). Run
`python3 $BATON/skills/ticket-open/sketch.py check <ticket text> --repo-dir <repo> --base
origin/<default branch>` and put its line in the pickup report: `SKETCH OK` — say so; `MOVED <path>` —
say the sketch must be redrawn before the build starts; `STALE SKETCH <old>→<new>` or
`MALFORMED SKETCH <line>` — say so too, same as a `MOVED` result — a `STALE SKETCH` on a drawing nobody
changed (a Sketch stamped before the hash's canonical markdown form, `docs/diagrams.md` § The sketch marker)
needs a restamp, not a redraw; `NO SKETCH` — nothing in the report.
Exit 1 (a `git` read failed) → report the `FAIL` line from stderr; never read the empty stdout as
`NO SKETCH`.

## 3. Decide — main session or a worker, and the model

`decision` from § 1/§ 2 is `delegate` or `main session`; `model` is the size. Default to it. Override only when
§ 2 changed the picture, or the ticket is now a **judgment** call (`docs/delegation.md` § Sizing table) that a
`sonnet` line missed — escalate to `opus` rather than let an uncertain fix land unreviewed.

- **Main session:** do the work here; nothing more to launch.
- **Delegate:** build the worker brief from `docs/delegation.md` § The worker brief (setup line, the issue and
  what "done" means, the fail-on-main test proof, the hard rules, the one-commit + push shape, the stop line,
  what to return — the brief quotes the `## Done when` block verbatim, and the return names the `DW-<n>` ids its
  tests cover) and launch it with `Agent`, `model` set explicitly to the sized model, in the **background**
  — the picking-up session keeps going (the registry, another ticket, answering the user) while it runs.

## 4. A missing or malformed Sizing line

Size it now — same table, same reasoning `ticket-open` would have used — and write it back into the body
(adapter below), replacing the body's Sizing line (or adding one), so the next pickup reads it directly instead of
re-deriving it. No comment carries it. Say the line you added and why.

## 5. Claim it

Where the tracker supports it, mark the ticket picked up before starting (adapter below) — so a second session
scanning the same tracker does not start the same ticket twice.

## Adapter — Jira (tracker.kind = jira)

1. **Read** the description and the comments via the tracker's read tool. `ticket-open` writes the Sizing
   line into the description, and a sized or corrected line replaces the description's line (step 2), so save the
   description and the comments to two files; `sizing.py parse --body … --comments …` takes the description's
   line, and the comments' last line only when the description has none. (Tickets opened before this change carry
   the opening block in their first comment; that case is the second one.)
2. **Write a sized/corrected line** into the description (edit the Sizing line in place, or add it), produced by
   `sizing.py format`, never hand-rolled, through `tracker.mcp_tools.edit` (the description field;
   `tracker_post.py edit` serves github only). No comment is posted for it.
3. **Claim** by transitioning to the environment's in-progress state (`tracker.transitions`, if the env config
   names one) and assigning the current user.

## Adapter — GitHub issues (tracker.kind = github)

Tools: `gh` with the token per skill `gh-cli` (`github.sandbox_token_prefix`), in one of `tracker.repos`.

1. **Read:** `gh issue view <n> -R <repo> --json body,comments`. `ticket-open` writes the Sizing line in the
   body, or in a first comment when it fell back to `gh issue comment`. Save the body and the comments (oldest
   first) to two files and pass both: `sizing.py parse --body <body file> --comments <comments file>`; the body's
   line wins, the comments' last line is read only when the body has none.
2. **Write a sized/corrected line** into the body, not a comment:
   `python3 $BATON/context-db/bin/sizing.py format <model> "<delegate|main session>" "<reason>"` gives the line;
   replace the body's `**Sizing:**` line with it (add it when there is none) in a body file, then
   `python3 $BATON/context-db/bin/tracker_post.py edit <n> --repo <repo> --body-file <file>` (exit 7 → read the
   ticket before retrying). Post no comment for it.
3. **Claim:** first `python3 $BATON/context-db/bin/tracker_post.py guard <n> --repo <repo> --for claim
   --title-has <words of the ticket you were asked for>` (exit 5 → stop, wrong or taken ticket; exit 6 → a `gh` call failed, read the ticket and retry), then
   `tracker_post.py edit <n> --repo <repo> --add-assignee @me`; add the repo's in-progress label too
   (`--add-label`) if one exists in its label set (`gh label list -R <repo>`) — don't invent one. Exit 7 means the read-back
   differs from what was asked (the write may have applied), exit 6 a `gh` call failed: read the ticket before retrying.

## Not in scope

Creating the ticket (the Sizing line's first write) → `ticket-open`. Posting progress once picked up →
`ticket-update`. Closing it → `ticket-close`.
