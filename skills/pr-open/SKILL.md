---
name: pr-open
description: "Checklist for opening a PR: sizing gate, commit and push (sign-queue where signed), body with the diagram set, ## For the operator and ## Verified, text and length checks, labels, reviewers, pr-watch, tracker link, Slack review draft where enabled. Use when writing a PR body and right after `gh pr create`."
metadata:
  version: "48"
  updated: "2026-12-03"
  reviewed: "2026-11-04"
  facts: "slack.review-venue,slack.channel,github.review_bot,github.owner_teams,tracker.kind,tracker.mcp_tools.edit,tracker.url_template"
---

# pr-open — what "the PR is open" means here

A PR is not open until all of this is done, in this order. The Slack review draft (step 6) runs only where the
environment has Slack (`systems.slack`); everything else holds in every environment.

**Read the config first** (from the workspace root; `K=python3 $BATON/context-db/bin/kit_profile.py`):
`$K get tracker.kind`, `tracker.url_template`, `github.review_bot`, `github.owner_teams`,
`systems.signed_commits`, `labels.shared`, `labels.repos.<repo>` (may be absent), `systems.slack`,
`slack.repo_channels.<owner/repo>`, `commits.default` / `commits.repos.<owner/repo>` (§ Commit style). Never hardcode any of these values.

0. **Sizing, then branch & push.** When the PR opens against a ticket that was never sized (an umbrella/epic
   ticket that predates `ticket-open`, or one no `ticket-pickup` ran on), size it once before it is built — the
   same read/verify/decide/write-back as `ticket-pickup` §§ 1–4: `python3 $BATON/context-db/bin/sizing.py parse
   --body <body file> --comments <comments file>` (the comments count only when the body has none). Exit 0 → honour
   it. Exit 1/2 → size it from `docs/delegation.md` § Sizing and write `sizing.py format <model> "<delegate|main
   session>" "<reason>"` into the body, not a comment: `tracker_post.py edit <n> --repo <repo> --body-file <file>`
   (Jira: `tracker.mcp_tools.edit`). `delegate` → a worker builds per `docs/delegation.md` § The worker brief and
   this session reviews the diff and opens the PR; `main session` → build here. No ticket → say so and continue.

   Then work in a worktree under `.worktrees/`. **Commit style first**: `python3
   $BATON/context-db/bin/commit_style.py resolve --dir <worktree>` names the convention (§ Commit style); every
   commit subject passes `commit_style.py check --dir <worktree> <msg-file>` before it is made or enqueued, and
   the PR title passes `commit_style.py title --dir <worktree> "<title>"`. If `systems.signed_commits` is true,
   commit + push go through `/sign-queue` — enqueue, tell the user in one line, create the PR once the branch is
   on the remote. Otherwise commit and `git push -u origin <branch>` directly.
1. **Create as a draft** with a body file (`gh pr create --draft --body-file …`; it goes ready only at step 8): Overview with the tracker link (`reference/links.md`),
   Changes, **Diagrams** (§ Diagrams), `## For the operator` (§ For the operator), `## Verified` (§ Verified — real command output, never a claim). Detail
   lives here, not in chat. Where `tracker.kind` is `github`, add `Closes #<n>` (or `Refs #<n>` for a partial
   step). The body's last line is the footer from the resolved-profile block in your SessionStart context —
   `session `<name>`` (`session-register` records the name); once a compaction drops that block, or it never
   printed, fall back to `python3 $BATON/context-db/bin/kit_profile.py footer`. Never an AI attribution line;
   every comment you post on this PR ends with it too. **Before `gh pr create`** (and before any later `gh pr comment`/`gh pr edit --body-file`
   on this PR), run `python3 $BATON/context-db/bin/kit_profile.py public-text-check <file> --repo <o>/<r>` —
   exit 0 → post; exit 1 → rewrite the hits generically and re-check; exit 3 → do not post (the env store could
   not be loaded; fix it or check the file by hand); a no-op when `<o>/<r>` is one of `tracker.repos` or not
   public. Then run the one body check, `python3 $BATON/skills/pr-open/pr_body_check.py <file>` (§ The body check): it
   runs `operator_brief.py check`, `verified.py check` and `length_check.py --surface pr`, and refuses a footer that is
   not last and a missing `Closes #<n>`/`Refs #<n>` line on a GitHub tracker. Exit 3 → fix first; the `LENGTH:` line
   is a warning (step 7), never a blocker; a long template overrides the budget via `length.repos.<o>/<r>.pr_words`.
2. **Reviewers**: `python3 $BATON/skills/pr-open/codeowners.py resolve <o>/<r> --pr <n>`: exit **0** → request exactly
   its `team:`/`user:` lines plus a non-empty `github.review_bot` (`gh api -X POST repos/<o>/<r>/pulls/<n>/requested_reviewers`);
   exit **3** → nothing to request; exit **2** is a failed read, never "nothing to request" — `reference/codeowners.md`.
3. **Labels — always, in every repo, whether or not the repo asks for them.** A PR without labels is not open.
   1. If `labels.repos.<repo>` exists in the env config, that is the repo's type/area/risk map — use it.
      Otherwise (or to confirm a name still exists) `gh label list -R <o>/<r> --limit 200 --json name -q
      '.[].name'` — never guess a name (an unknown one silently creates a bare label).
   2. Pick exactly one **type**, one or more **area**, and a **risk/handling** label when one applies
      (`reference/labels.md` § The three axes). Under the conventional style `commit_style.py label "<title>"`
      gives the type (`enhancement` / `bug` / `documentation`, empty for the others); spell type labels as
      `labels.shared` does.
   3. Apply with `gh api -X POST repos/<o>/<r>/issues/<n>/labels -f 'labels[]=…'` and re-read the PR to verify.
   4. No name for an axis that applies → **create a best-practice label**, never ship unlabelled
      (`reference/labels.md` § Creating one). Dependabot's automatic labels are never added by hand.
4. **Watch**: arm `/pr-watch` on the head (`PR_WATCH_WORKTREE=<checkout> bash $BATON/skills/pr-watch/pr-watch.sh <o/r> <n> <head>`).
5. **Tracker**, one pointer rule per kind (`ticket-update` § Sync — core, step 3). `jira`: the one line `**PR** <url>` is the
   whole comment; where the PR is the deliverable, move it to *In Review* (`tracker.transitions.in_review`).
   `github`: `Closes #<n>` in the body is the link, so post no comment; add the in-review label if the repo uses one.
6. **Slack review request — as a DRAFT, never sent — only when `systems.slack` is true.** When it is false,
   skip the step and say so in one line ("no Slack in this environment — reviewer request on GitHub is the ask").
   Channel = `slack.repo_channels.<owner/repo>` (the env fact `slack.review-venue <owner/repo>`); no entry →
   `/env-init slack.review-venue <owner/repo>` (never type a channel id from memory). Create the draft through
   `slack-draft`; the user reviews and sends it. Run `python3 $BATON/context-db/bin/drafts.py asked --to <who> --about <ref>` first: no second draft for
   a pending one, and the tool cannot update it, so say what the user changes (`slack-draft` § 1, § 3). Shape: `reference/slack-review-request.md`.
7. **Tell the user** in one line: PR link + labels + where the ask went ("review-request draft is in
   #<channel>" or "reviewers requested: …") + the resolved Sizing line from step 0 when a ticket was sized
   ("sizing: `sonnet`, delegate") + step 1's `LENGTH:` line (`LENGTH: over (<n> words, budget <m>)` when over)
   + the `DONE WHEN:` line of § Verified step 5 when the ticket has ids.
8. **Ready — last, and only on a clean check.** After the miss check (§ Verified step 6), the reviewers, labels and
   watch, run `python3 $BATON/skills/pr-open/pr_body_check.py <file> --pr <o>/<r> <n>`; it calls `verified.py check`
   without `--allow-failed`. Exit 0 → `gh pr ready <n> -R <o>/<r>`. Exit 3 → fix the named line, push, re-run; the
   PR stays a draft. Exit 2 → the check could not run; fix that, never mark ready past it. A PR whose own verify
   command failed (§ Verified step 1) stays a draft and is said so in step 7.

## The body check — one script, before create and after every own push

`pr_body_check.py <file> [--pr <o>/<r> <n>] [--tracker-kind <kind>]` prints one block: `OK <rule>` / `FIX <rule>`
lines, then the `LENGTH:` line. Exit **0** ok, **3** fix first, **2** could not check. On a file it runs the
operator-brief, `## Verified` and length checks plus two rules: the footer is the last line that is not a comment,
and a `Closes #<n>`/`Refs #<n>` line exists where `tracker.kind` is `github`. With `--pr` it adds the diagram marker
check (`diagram-plan.py --check`), at least one label, and the `## Verified` `Head:` against the PR's head (`STALE
<old> → <new>`). The `LENGTH:` and `LINT:` lines are warnings; every other line must be clean before step 8.

**After every push this session makes** (a fix, a merge of `origin/main`, a review round) run, in the same turn:
`verified.py run` for the new head, paste its block, then `pr_body_check.py <file> --pr <o>/<r> <n>`, then update the
body. The `pr-watch` head-move event is the reminder for someone else's push only: with `PR_WATCH_WORKTREE` set
the session's own push prints no event.

## Diagrams — the right set for this PR's content, derived from the diff

A reviewer should see *where the change sits*, *what changes*, *what runs* and, on a feature PR, *why this shape*
— without reading the diff, and nothing the PR does not raise. One artifact per question the content raises, in
the form the content needs (Mermaid for graphs and flows, a table for a delta or WHY), planned by the script from
the diff, never by habit (`reference/diagrams.md` § Why this shape).

1. With the branch pushed or the diff local, run `python3 $BATON/skills/pr-open/diagram-plan.py --repo <repo-dir>
   [--base origin/main] [--type bugfix|refactor|feature]` (or `--pr <owner/repo> <n>` after create). It prints the
   facets, the plan (`WHERE`/`WHAT`/`RUNS`, `?` = conditional), notes, and the `<!-- diagram-plan: … -->` marker.
2. Draw **exactly** the planned blocks under `## Diagrams`, WHERE → WHAT → RUNS, each with a one-line caption
   naming its question; a conditional block only when its clause holds, else one line why not. Add the WHY table
   (`reference/diagrams.md` § WHY) on a feature PR with a real alternative. `SKIP` → one line, no block. Drawing
   is delegated to a Sonnet worker with `docs/diagrams.md` § The drawing brief; the main session validates and pastes.
3. Directly under `## Diagrams`, paste the `Sketch:` line when the ticket carries a sketch marker for this repo
   (`diagram-plan.py --sketch <ticket-text>`, `reference/diagrams.md` § `--sketch`; add only the ` — <reason>`
   for `differs`). Paste the plan marker as the section's last line.
4. Validate every Mermaid block (`reference/diagrams.md` § Rules that hold for every block), then create/update the PR.
5. **On every later push** run `diagram-plan.py --pr <o/r> <n> --check` — `OK` / `DRIFT <old> → <new>` / `NO
   MARKER` / `MALFORMED MARKER <line>` (fix a hand-edited marker, don't just redraw), the last three exit 3; its
   `LINT:` lines only warn (`reference/diagrams.md` § Lint). On drift, redraw in the same turn as the code (and
   re-run `--sketch` when the ticket has a marker). Before creating or updating the PR, and after any redraw, run
   the cold-reader gate on `## Diagrams` (`docs/cold-reader.md`) unless the plan is `SKIP`. `pr_body_check.py --pr`
   runs this check with the other body checks (§ The body check); re-run it after every own push.

Exit codes, the facet → question matrix, the `ddl` facet and the block rules: `reference/diagrams.md`.

## For the operator — what the change means for whoever runs it

Between `## Diagrams` and `## Verified`, write `## For the operator`: the four lines of `docs/operator-brief.md` (`Can now:` ·
`Do differently:` · `Check with:` · `Not covered:`; ≤ 20 words each; `Nothing.` when nothing applies), from the diff and `## Done when`.
Before `gh pr create` and on every push run `python3 $BATON/skills/pr-open/operator_brief.py check <file>` (warns, exit 0; `pr_body_check.py` turns a warning into a refusal); then the
cold-reader gate on the four lines alone (`docs/cold-reader.md` § The operator block) unless all say `Nothing.`; a miss rewrites the block first.

## Verified — real command output, never a claim

`WORKSPACE.md` § Verification: done is an observation, not a claim.

1. Read `verify.repos.<owner/repo>.cmd` / `.timeout` (default 300). Declared → in the worktree, on the
   pushed head, `python3 $BATON/skills/pr-open/verified.py run --repo-dir <worktree> --cmd "<cmd>" --timeout
   <s>` prints the block to paste under `## Verified` as-is. A non-zero exit (or a timeout) → `gh pr create
   --draft`, keep the failing tail, say so in your one-line report — never hide or retry it; only then `check --allow-failed`.
2. No declared command → cite the commands you actually ran, one `` `cmd` → `output` `` line each; ran none →
   `Not verified locally: <reason>`. A claim alone ("tests pass") is refused, each line judged alone: `claim · <evidence>`, a `#n` in the claim is not; `## Verified how` exits 3.
3. `## Not in this PR` and `## One honest limit` are optional, ≤ 3 lines each — `## One honest limit` also carries every due `Assumed:` line still open on the session whose tag is `(revisit: pr-open)` (`docs/assumptions.md` § Checkpoints — `ticket-update` and `session-end` lines stay where they are), each verbatim in that doc's grammar, `Assumed: <one line> (revisit: pr-open)` — the tag is part of the line, not commentary — outside those three lines (at most 4), asked in the carousel before `gh pr create`.
4. Before `gh pr create`, and on every later push: `python3 $BATON/skills/pr-open/verified.py check <file>
   [--allow-failed] [--pr <o>/<r> <n>]` — refuses a bare claim; with `--pr` prints `STALE <old> → <new>` (exit 3) when the
   recorded head moved; rerun it in the same turn as the push, through `pr_body_check.py` (§ The body check). Shapes and examples: `reference/verified.md`.
5. **Done when, beside step 4.** A ticket whose `## Done when` carries `DW-<n>` ids: one `## Verified` line per id the PR proves,
   `DW-<n> · <evidence>`, then `python3 $BATON/context-db/bin/done_when.py coverage --ticket <ticket-file> --body <file>` (the
   ticket file holds its body, then its comments, oldest first) with every `verified.py check`. `DONE WHEN: covered` (exit 0) → go on; `gap DW-n[, …]` (exit 3) → prove the id, or answer it in `## One honest limit` as `DW-<n> · <why it is not verified>`, then re-run; exit 1 → no ids, skip. A PR closing several tickets whose ids collide qualifies each line with its ticket's key, `DW-<n> (<key>) · <evidence>`, and runs `coverage` once per ticket with `--key <key>` (`reference/verified.md` § One PR, several tickets). Step 7 reports the line(s) (`reference/verified.md`).
6. **Miss check, before ready.** Fork `docs/miss-check.md` on the body; its result line (`Miss check: clean` or `fixed <n>, open <m>`) goes under `## One honest limit`, outside its three lines like the `Assumed:` lines, an unfixed `MISSED` into the same turn's carousel, the run into the log through `ctx_log` (`section: Log`; `--section Log` on the Bash route).

## Commit style, links, scope

- **Commit style**: Conventional Commits unless the repo overrides it (`WORKSPACE.md` § Rules → Workflow & scope);
  the resolver checks the repo's marker, then the env config, then the kit default — never the recent log.
  Grammar and gates: `reference/commit-style.md`.
- **Links**: every ticket/PR reference on every surface this checklist touches is a clickable link, never a bare
  key or URL (`reference/links.md`). No review DMs to individuals; a follow-up nudge is the user's decision.
- **Not in scope**: merging, re-requesting the bot, thread handling (`/pr-watch` + the repo's Coordination rules
  in `.context/repos/<repo>.md`); signing mechanics (`/sign-queue`, only where `systems.signed_commits` is true).
