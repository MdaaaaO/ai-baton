---
name: ticket-close
description: "Checklist for closing a ticket (Jira or GitHub issues): outcome comment with one pointer line per DW id (evidence_check), close reason, delivering PRs linked, context-doc flush. Invoke when a ticket's work is finished, decided against, or abandoned."
metadata:
  version: "23"
  updated: "2026-12-02"
  reviewed: "2026-11-04"
  facts: "tracker.kind,tracker.close_reasons,tracker.mcp_tools.edit,tracker.mcp_tools.transitions_list"
user-invocable: true
---

# ticket-close — leave a ticket a reader can trust cold

A closed ticket should let anyone reconstruct what shipped and what was deliberately left, from the
ticket alone. One final comment, the correct transition, links intact.

**Pick the adapter first:** the resolved-profile block already in your SessionStart context names `tracker: kind=…`; once a compaction drops that block, or it never printed, fall back to `python3 $BATON/context-db/bin/kit_profile.py get tracker.kind` (from the workspace root). Follow **exactly one** adapter below. Any other kind → say "no tracker adapter for
kind X in this environment" and stop.

## Core — every tracker

1. **Final comment** — a status with pointers, not a recap: the PR, CI and the ticket body already carry the
   evidence. For a ticket delivered by **one PR**:
   ```
   ✅ 2026-09-14 — Closing: <outcome in one line>

   DW-1, DW-2 · delivered in <PR link>
   DW-3 · not delivered — <why>
   For the operator: <link to the PR's `## For the operator` section>
   **Out of scope / left as is** — anything deliberately not done, so it doesn't read as missed
   ```
   One line per `DW-<n>` id, none skipped; ids delivered by the same PR share a line with that PR's link as the
   pointer (a PR that closed several tickets qualifies its lines `DW-<n> (<key>) · …` — take this ticket's key's
   and the unqualified ones, as `done_when.py coverage --key <key>` counts them). List the ids with
   `python3 $BATON/context-db/bin/done_when.py parse <ticket body + comments file>`; the delivering PR's
   `## Verified` and `## One honest limit` lines are where the evidence lives, so **link, never copy**: no second
   **Verified** block, and no copy of the operator block (a link to its section instead). Write a Verified line
   only for a fact the PR, CI and earlier comments do not show, the one-line form `ticket-update` § Comment grammar
   defines. A `not delivered` id with the ticket closing as `done` also appears under **Out of scope / left as is**.
   Links rendered from `tracker.url_template`. Several PRs, or no PR → list each PR with its ids, still pointers. **Epic close exception:** an epic's close comment carries the four operator lines as `swarm-run` step 8 writes them, and is not posted without them; a single-PR ticket links.
   No delivering PR (decided against, abandoned) → leave the operator line out.

   **For the operator** — link, never copy. `python3 $BATON/skills/pr-open/operator_brief.py extract --pr <o>/<r> <n>`
   exit 0 → the PR has the section, link it. Exit 1 → that PR predates the rule: write `For the operator: none recorded
   (<PR link> predates it)`. Exit 2 → the read failed: report it and re-run, never write `none recorded`.

   **As-built — only on a finding, and only when the ticket carries a sketch marker** (`docs/diagrams.md` § The sketch
   marker; No marker → nothing). Run `python3 $BATON/skills/ticket-open/sketch.py check <ticket text> --repo-dir
   <repo> --base <merge sha>` and compare the delivering PR's `## Diagrams` `Sketch:` line. Add
   `As-built: #<pr> — Sketch: differs (+a, −b) — <reason>` (or the `MOVED`/`STALE` result) only when it
   differs; a match writes no line.
   **Miss check — before the comment posts.** Fork `docs/miss-check.md` on the drafted comment, the ticket's `## Done when` and the delivering diff; log the run through `ctx_log` (`section: Log`; `--section Log` on the Bash route). Write a `Miss check:` line (`fixed <n>, open <m>`) into the comment only on a finding; a clean run writes none. Put an unfixed `MISSED` into the same turn's carousel. No delivering diff → skip it in one line.
2. **Post via a file — both adapters run this, not just GitHub's.** Write the comment to a file, then run,
   in order: `python3 $BATON/context-db/bin/evidence_check.py <file>` — exit 0 → continue; exit 3 → fix the
   comment (add the missing evidence item(s), named on stderr) and re-check, never post as is; exit 2 → the
   file couldn't be read — fix the call or the file, never post. Also run
   `python3 $BATON/context-db/bin/length_check.py <file> --surface comment` (a warning, never a block). On GitHub, also run
   `python3 $BATON/context-db/bin/kit_profile.py public-text-check <file> --repo <repo>` — exit 0 → post;
   exit 1 → rewrite the hits generically (never post the file as is) and re-check; exit 2 → fix the call or
   the file, never post; exit 3 → do not post — the env store could not be loaded, so the check did not
   run; fix the store or check the file by hand before posting; a no-op when `<repo>` is one of
   `tracker.repos` or not public. Then post from that file, never by pasting the text: GitHub —
   `gh issue comment <n> -R <repo> --body-file <file>`; Jira — the file's text as the body of
   `tracker.mcp_tools.comment`.
3. **Confirm delivering PRs are linked** and merged; don't resolve a PR review thread that's waiting
   on a third party (`WORKSPACE.md` § Rules — the open thread is the gate).
4. **Close with the right outcome** — one of three, each a key under the adapter's config:
   shipped → `done`; decided-not-to-do on merit → `wont_do`; abandoned / superseded → `cancelled`.
5. **Flush + close out** — run `session-handoff` (through its ctx tools): context-doc Session log +
   relevant section, tick `.context/reference/priorities.md`, archive the context doc if the initiative
   is fully done, update `MEMORY.md` if a note changed.

## Adapter — Jira (tracker.kind = jira)

- **Final comment** per Core § 2 (`tracker.mcp_tools.comment`).
- **Transition + resolution** via `tracker.mcp_tools.transition` (check the transitions actually
  available first via `tracker.mcp_tools.transitions_list` — ids drift):
  - Shipped → **Done** (`tracker.transitions.done`).
  - Won't Do → `tracker.transitions.wont_do`; if only Done is exposed, transition Done then edit via
    `tracker.mcp_tools.edit` with `{"resolution":{"name":"Won't Do"}}` and retitle `(won't do — reason)`.
  - Cancelled → `tracker.transitions.cancelled`.

## Adapter — GitHub issues (tracker.kind = github)

`gh` with the token per skill `gh-cli` (`github.sandbox_token_prefix`), in one of `tracker.repos`.

- **Final comment** per Core § 2 (`--body-file`).
- **Close reason replaces the transition.** Resolve the value for the outcome key with `get --nonempty`
  and **stop if the lookup fails** — a plain `get` would let a configured-but-blank reason (`""`) through,
  and an empty `--reason` would close the issue as `completed` with no error:
  `reason=$(python3 $BATON/context-db/bin/kit_profile.py get --nonempty tracker.close_reasons.<done|wont_do|cancelled>) || { echo "close reason missing — run python3 $BATON/context-db/bin/kb.py migrate"; exit 1; }`
  then pass it **quoted**: `gh issue close <n> -R <repo> --reason "$reason"`. GitHub knows only two reasons, so
  `done` → `completed` and both `wont_do` and `cancelled` → `not planned` (the value has a space; `not_planned` is
  rejected by `gh`, and a store still carrying it is fixed by `kb.py migrate`). For `wont_do`, also retitle
  `(won't do — reason)` (`gh issue edit --title`) so it doesn't read as cancelled.
- **Parent:** tick this issue's `- [ ] #<n>` line on the parent/tracking issue (`gh issue edit` with
  the re-read body); close the parent too if this was its last open child.
- A PR body carrying `Closes #<n>` closes it on merge as `completed` — still post the final comment (the single-PR template above).

## Not in scope
Creating → `ticket-open`. Progress updates → `ticket-update`. The PR merge itself →
`sign-queue` (`systems.signed_commits` environments) / `pr-watch`.
