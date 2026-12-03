---
name: ticket-update
description: "How a session posts a progress update on a tracker ticket (Jira or GitHub issues): one lean, dated DELTA comment, label/status sync, an optional pointer to the thread or PR. Invoke whenever a ticket step lands or direction changes."
metadata:
  version: "25"
  updated: "2026-12-02"
  reviewed: "2026-11-04"
  facts: "tracker.kind,tracker.mcp_tools.edit,tracker.mcp_tools.transitions_list,tracker.mcp_tools.remote_link,tracker.write_api,tracker.setting cloud_id"
user-invocable: true
---

# ticket-update — a ticket comment is a delta, not a re-statement

The comment stream on a ticket **is** its trace: reading top-to-bottom should tell the story with
no duplication. Each comment adds only what changed since the last. Precise over verbose — senior
readers get the TLDR line; detail only where it carries evidence.

**Pick the adapter first:** the resolved-profile block already in your SessionStart context names `tracker: kind=…`; once a compaction drops that block, or it never printed, fall back to `python3 $BATON/context-db/bin/kit_profile.py get tracker.kind` (from the workspace root). The grammar, cadence and flush below are tracker-neutral; the posting/sync mechanics
follow **exactly one** adapter. Any other kind → say "no tracker adapter for kind X in this environment"
and stop.

## Comment grammar

One dated comment, **delta only**: what changed since the last comment, for a teammate who already has the PR
and the ticket body. A bold headline (≤1 line, em-dash lead — the scannable TLDR) is the only required part;
every section below is optional and appears only when it has something new. The one exception: a Jira PR pointer is the single line
`**PR** <url>`, with no headline. Never restate a prior comment, the PR or the ticket body.

**Budget: about 80 words, or 5 lines outside tables.** Before posting run
`python3 $BATON/context-db/bin/length_check.py <file> --surface comment` — it prints `LENGTH: ok` or
`LENGTH: over (<n> words, budget 80)` and never blocks; over budget → cut to the delta or link the detail.

```
🟢 2026-09-14 — <status headline>

**Win** — what landed, as a link (PR / commit / query result), not a retelling of it
**Pivot** — **Was** … / **Now** … / **Why** …   ← ONLY when direction changed; the "indication" marker
**Next** — the next concrete step + who owns it
**Verified** — <result> · <evidence>   ← ONLY for a fact no linked PR, CI run or earlier comment shows
```

- **A delta that adds scope goes into the body.** The body is the durable home: the Done-when probe at pickup and
  the Sizing read take it first. So scope a comment would add is written into the body as a dated checkbox line, `- [ ] <the
  added scope> (YYYY-MM-DD)`, under a `**Deltas (YYYY-MM-DD)**` block after the Plan (the block is created the
  first time), through `python3 $BATON/context-db/bin/tracker_post.py edit <n> --repo <repo> --body-file <file>`
  (read the body, add the line, write the file back); on Jira the same edit goes through `tracker.mcp_tools.edit`
  (the description field), since `tracker_post.py edit` serves github only. An epic re-plan is the exception: its
  delta goes inside `## Plan` in the form `epic-decompose` § 7 gives. The comment is one line that names the change. A new
  Done-when id is folded into the body by `ticket-open`.
- **Voice.** A comment posted from the user's account does not name the user in the third person.
- **Omit empty sections.** A quiet update may be just `🟢 … — **Next** …`. Don't scaffold blanks.
- **A due `Assumed:` line renders as its own line** — `Assumed: <call> (revisit: ticket-update)` — in
  this DELTA, asked in the carousel the same turn as the post (`docs/assumptions.md`).
- **One line per section**; a bullet list only when there is genuinely >1 item; a Markdown table
  only when comparing numbers (counts / diffs / days); `code` for identifiers.
- **Pivot is three one-liners — `**Was** — … / **Now** — … / **Why** — …`,** on every ticket, sketch
  or not. *Why* cites the ledger line (`docs/carousel.md` § After the answer, *Key decisions & gotchas*)
  when the pivot follows a recorded decision, else one clause.
- **Pivot and the sketch — only when a marker is there.** The ticket carries a sketch marker
  (`docs/diagrams.md` § The sketch marker) **and** this Pivot moved WHERE it sits or WHAT its shape
  is → re-stamp the Sketch with the pivot's NEW placements, same shape `ticket-open` uses to stamp it the
  first time: `python3 $BATON/skills/ticket-open/sketch.py stamp --repo-slug <owner/repo> --paths <entry>[,<entry>…]
  --components <name>[,<name>…] --tracker <tracker.kind>`, post the new marker as part of the Pivot (`sketch.py check` reads the last marker from the ticket text at
  pickup and close), and link the new sketch from the Pivot instead of copying a before → after
  rendering. No marker on the ticket → nothing changes here.
- **Verified is for what nothing else shows.** Write it only for a fact that no linked PR, CI run or earlier
  comment shows, as one line. Any evidence shape below is valid; the short form is the result plus a pointer (a link, `#<n>` or a sha), and `` `cmd` → `output` `` stays where the command is the evidence.
- **Verified is anchored to the system of record** — label it `(system of record)`: deploy
  imageTag/health, SQL result, CI check — never a proxy signal (`WORKSPACE.md` § Verification).
- **Every Verified claim carries an evidence item** — one line, `**Verified** — <claim> · <evidence>`.
  `<evidence>` is a command with its output line (`` `cmd` → `output` ``), a
  URL, or a PR / commit reference (`#<n>`, `<owner>/<repo>#<n>`, a commit hash, or a PR URL) —
  `context-db/bin/evidence_check.py` checks that shape is there, never that the claim is true.
- **Links clickable** everywhere — keys rendered from `tracker.url_template`, PRs by full URL; mentions follow the adapter.
- **Status glyphs, one leading:** 🟢 progressing · 🟡 waiting/soft-blocked · ⛔ blocked · 🔵 pivot · ✅ done.

## Cadence — post landed changes, not steps

Two overlapping comments an hour apart is noise. Post once when a step lands; a correction in the same step edits that comment, under the conditions of § Edit the last comment vs. post a new one. The stream carries one entry per state change a
*stakeholder reading the ticket* needs — not one per sub-step you finish.

- **Post the landed event, not the "about to."** "Re-approved, merging next" then "merged" 40 min
  later is **one** comment, posted at the merge. Only post an in-progress state when someone is
  *waiting on it* — a block, a handoff, a decision needed — where the status itself is the point.
- **If the next step will supersede this one in the same session/hour, wait and post once** — the
  reader wants the resolved state, not your keystrokes.
- **Superseding a recent comment = a tight delta, not a re-frame.** When an update lands what a
  recent comment listed as *Next*, add only the new fact and write `**Next** unchanged` (or just the
  one changed item). Don't restate the Win/Verified the prior comment already carried.
- **Verify only the NEW fact.** Don't re-verify a PR head or checks a prior comment already logged —
  the merge comment verifies the *merge commit* + final-head checks, not the build/tsc/signature the
  pre-merge comment already covered.
- **Rough floor:** if you posted <~2h ago and only your own incremental progress changed (nothing a
  reader must act on), fold it into the next real update instead of a new comment.

### Edit the last comment vs. post a new one

The gate is **not the clock** — it's *did notify-worthy state change, and has anyone engaged yet?*

- **Edit** your own most-recent comment (rather than post a new one) only when **all** hold: it's
  still the newest comment, nobody has replied/reacted to it, and **no notify-worthy state changed** —
  you're correcting or completing the *same* update: a wrong link, an empty section to drop, the
  merge-commit hash on a comment you posted *as* the merge. Flag the change visibly —
  `_(edited HH:MMZ — added merge sha)_` — so the trace isn't silently rewritten.
- **Post a new dated comment** whenever the state genuinely flipped — merged, blocked, unblocked,
  pivoted, a decision landed. These are *notify-worthy*: a new comment timestamps the flip and pings
  watchers; an edit does neither reliably and can orphan a reply already made. Editing is bookkeeping,
  never the way to record a state change.
- **Never edit to "keep the ticket current"** by rewriting an older comment into today's state — that
  erases the trace. The stream stays append-only; the current state is simply its newest entry.

## Sync — core

1. **Post via a file — both adapters run this, not just GitHub's.** Write the comment to a file, then on GitHub run
   `python3 $BATON/context-db/bin/tracker_post.py post <n> --repo <repo> --body-file <file>`: it guards the ticket
   (open; with `--title-has <text>` the title must also contain it, without it the title is not checked), runs `check` (evidence, public text and `length_check.py <file> --surface comment`, whose
   length line is a warning, never a block), skips a repeat of your last comment and posts. Exit 0 → done; exit 1 → rewrite the lines it names and re-run; exit 5 → refused (closed, wrong title), stop and read the ticket; exit 6 → a `gh` call failed, read the ticket before retrying; exit 2, 3 or 4 → do not post, fix the call or the store. Jira — run `python3 $BATON/context-db/bin/tracker_post.py check <file> --surface comment` (no `--repo`: a Jira tracker has none, so the public-text part is skipped; exit 0 post · 1 rewrite the lines it names, never post as is · 2 bad call or unreadable file, fix it · 3 not checked, fix the store), then the file's text as the body of `tracker.mcp_tools.comment`. Token per skill `gh-cli` (`github.sandbox_token_prefix`);
   `<repo>` from `tracker.repos`. The comment is `tracker_post.py post`, never a bare `gh issue comment`.
2. **Status** matches reality (adapter below). **Labels** stay honest (`ticket-open` § Labels / the
   repo's label set) — e.g. add `bug` once it turns out to be one, matching the PR label.
3. **Pointer (thread ↔ ticket, when feasible).** The ticket carries the discussion with a *pointer*,
   not a copy — a one-line `**Thread** <url>` / `**PR** <url>` is the sanctioned form on Jira (for a PR link it is the whole
   comment), no write scope needed; on GitHub issues a PR link is never a comment, `Closes #<n>` is the link. A tracker-native remote-link object (adapter below, where write
   access exists) is additional, never a substitute. No live bidirectional sync exists; never paste
   thread contents back and forth (and never a local `.context/` path).
   The opening block's own Links — epic/parent, related tickets — already live in the description (Jira) or
   body (GitHub); a DELTA comment adds a *new* pointer, it never restates them.
4. **Flush in lockstep.** The same delta goes to the context doc's Session log (`session-handoff`).
   The ticket is the team-facing trace; the context doc is the private handoff — keep them aligned,
   not identical (the ticket is not a mirror of `.context/`).

## Adapters — Jira and GitHub issues

Follow exactly one, by `tracker.kind`. Comment: Sync — core § 1 in both. **Jira** — status via
`tracker.mcp_tools.transition` (In Progress → In Review once the PR is up → Done at `ticket-close`); the PR pointer is one line, `**PR** <url>`, and that line is the whole comment (the grammar's one headline exception), optionally mirrored as a remote issue link when
`tracker.write_api` is true; @-mentions need an ADF cc, not a markdown mention. **GitHub** — status = labels
+ milestone (no workflow states, `tracker_post.py edit`); the PR pointer is `Closes #<n>` in the PR body, so post **no** comment for a PR link; a thread URL pointer is `#<pr>`/the URL, GitHub cross-links
itself; edit-the-last-comment is `gh issue comment <n> --edit-last` (bare: `tracker_post.py` has no comment edit). Full per-adapter mechanics (mention
format, transition ids, the remote-link check/create sequence, cloud id, the write-scope fallback):
`reference/adapters.md`.

## Not in scope
Creating the ticket → `ticket-open`. Closing it → `ticket-close`.
