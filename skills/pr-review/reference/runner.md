# runner.md — delegating steps 1–4 to the review-runner child

Why: the session holding the review queue is long-lived (`/loop 2h /pr-scan`), and everything it
reads is re-billed on every later tick. A PR snapshot is 20–100K tokens; three of them make the
"compacted giant" `WORKSPACE.md` § Cost & context hygiene warns about. So the diff, reviews, threads and
the verification round-trips live in a child that dies after the review, and the main session keeps
only the sheet, the walk with the user, the post, and the KB write-back.

## Where each step runs (cost model, 2026-09-19)

| Steps | Runs in | What enters the main prefix |
|---|---|---|
| 1–4 snapshot · KB · review pass · verification (+ the modelling checks) | **`review-runner` child** — Opus `effort: medium`, ≤ 60 turns, no CLAUDE.md. The steps live only in `$BATON/agents/review-runner.md`; it works from the **bundle** `fetch-context.sh` writes plus the named exceptions in its § Contract | its return only: the 5a overview + `CTX:` / `NEEDS` / `NOTE:` lines (≤ 3K tokens) |
| `follow_up` delta close-out (attended only) | **`delta-runner` child** — Sonnet, ≤ 15 turns, reads `delta.patch` and `prior.json` only; `fetch-context.sh --delta-check` judges its verdict (§ Delta re-review) | `DELTA` / `P<n>` / `CTX:` lines, then the gate's one line |
| `--auto` trivial-PR pass | **`auto-runner` child** — Sonnet, ≤ 15 turns (`reference/auto-approve.md`) | `AUTO:` / `CTX:` / `NEEDS` lines |
| `--unattended` auto-COMMENT pass (opt-in) | same `review-runner` child — no shortcut on the review itself | its return only, same as 1–4 |
| 5 walk · 6 post · 7 replies | **main session** — AskUserQuestion needs the user; the post carries their login | `$CTX/triage.json`, `walk.json`, `replies.draft.json`, `replies.json`, the preview `post.sh --interactive` prints, its one result line |
| 5b deep dives | one-question `opus` `Agent` spawned from the main session | its ≤ 10-line answer |
| 8 KB write-back | main session, sourced from `triage.json` `evidence` + the walk decisions | the KB's traps slice (any `##`/`###` heading containing "traps") |

The main session never opens `$CTX/diff.patch`, `files.json`, `reviews.json` or `threads.json` itself; if a walk
question needs them, that is a deep dive (a child reads them). `--deep` spawns its lenses **inside** the runner (it
has `Agent`), so the main session sees one return either way. `--local` runs the runner's steps in-session — only
for a session that exists for this one review and ends after it, never in the `pr-scan` monitor session.

## Spawn (main session, after step 0 Coordinate)

The bare name first (setup's workspace-level copy); `"ai-baton:review-runner"` only when the Agent tool lists no bare `review-runner`.
```
Agent(
  subagent_type: "review-runner",            # $BATON/agents/review-runner.md — Opus, no CLAUDE.md
  description: "review-runner <repo>#<pr>",
  prompt: <template below>
)
```
Run it in the background; relay nothing until it returns. Never spawn two runners for one PR.

**`--deep`** goes into the prompt's `Flags:` **only** when the user passed it or the queue row is over `deep_lines`
(the `!` marker); a write-audit-publish / layer-placement / grant change is a reason to *suggest* `--deep` to the
user, not to set it.

A modelling PR (`manifest.json.modelling`) is probed by the runner itself, before its review pass
(`$BATON/agents/review-runner.md` step 1): the main session runs no datalake probe before spawning.

The runner works from the **bundle** `fetch-context.sh` writes (`head/`, `base/`, `diffs/`, `bundle.json`,
`kb-traps.md`) — it should not spend turns on `gh api contents`, `git show` or CI logs. If a returned sheet
shows it did (many `gh`/`git` calls in its transcript, or `NEEDS fetch failed`), that is a bundle gap to
fix in the script, not a prompt to repeat. A file left out on purpose is a line in `skipped.tsv` (`size: <n> bytes` over
`bundle_blob_max_kb`, `size: ~<n>KB` over the older line-count cap `bundle_max_kb`, `glob:` from `bundle_skip_globs`, `cap:`, `fetch-failed:`, `no-patch:`): its diff is still in `diffs/` and
`diff.patch` (a file whose `bundle.json` `diff` is null has none: `coverage.unreadable` names it, whatever its row says), and `files.json` carries no `patch` field. A `repo-rules/<file>` row is no touched file: it is the repo's rule file, read at the baseline ref (`review-runner.md` step 2). `voice.md` (config.json `voice_file`, 30 lines and 8192 bytes at most) is the workspace's wording rule, read only by `review-runner.md` step 6; absent when the key is unset.

## Delta re-review (`follow_up`, attended only)

A re-review where the author pushed after our kit review. Never under `--unattended` or `--auto`: those rows spawn the
`review-runner` exactly as before, and nothing on this path posts without the walk.

1. **Fetch first.** `bash $BATON/skills/pr-review/scripts/fetch-context.sh <owner/repo> <pr>` in the main session; only its
   summary lines enter the prefix. In `follow_up` mode with at least one earlier finding of ours it prints a `delta:` line
   (the `fetch-context.sh` header defines `prior.json`, `delta.patch` and every reason). No `delta:` line, or
   `delta: full runner - <reason>`: spawn the `review-runner` (§ Spawn) with the `follow_up` line of the prompt template.
2. **`delta: eligible …`**: spawn `Agent(subagent_type: "delta-runner", prompt: "<owner/repo>#<pr> @ <head>. CTX: <path>")`
   (`$BATON/agents/delta-runner.md`). It writes `$CTX/delta.json` and returns `DELTA` / `P<n>` / `CTX:` lines.
3. **The gate, in the main session:** `bash $BATON/skills/pr-review/scripts/fetch-context.sh --delta-check $CTX`. It passes
   only when every changed line of the delta sits at the lines of an earlier finding that cites its hunk, each finding's own
   lines get a code change, and the inputs match the fetch's seal (the rule: the `fetch-context.sh` header). A code change
   is one token (a run of letters, digits and `_`, or one other character; whitespace and format characters dropped) that
   the finding's removed lines hold more often than all added lines of its file, or its added lines more often than all
   removed lines, both in the lines' code part (the text before a comment marker) and in their full text. So text that is
   only rearranged never counts, wherever a comment marker or string falls, and a comment-only edit never counts. The gate
   judges text, not meaning: a block-comment body line with no marker reads as code, so its edit counts as a text change,
   and the runner's verdict and your walk judge whether it fixes the finding. It is strict on purpose: a commented-out line
   or a fix whose tokens also occur elsewhere in the file's patch goes to the full runner. The gate reads no GitHub: a head that moved after the fetch is caught by the post
   step's own head check (`post.sh` exit 3). Its exit decides, never the runner's
   lines: `0` → the close-out below; `3` → spawn the `review-runner` for the same PR (it fetches
   again, and reads `delta.patch` and `prior.json` for its ledger); `2` → a usage or config error: fix it, then run the
   gate again.
4. **Close-out (exit 0).** The gate wrote `triage.json` (no finding), `sheet.json` (`recommend` `COMMENT`) and
   `replies.draft.json`. Print the `DELTA` block and the gate's line as the 5a overview; there is nothing for 5b. The 5c event
   question proposes the one-line `COMMENT` body `Checked: the changes since <marker head7>; every earlier finding is
   addressed.`; `APPROVE` is the user's own pick there, as on any walk (`scope.md` § Event recommendation). It posts
   through `post.sh $CTX --interactive` (step 6), and the thread replies through `reply-threads.sh` (step 7): the draft holds
   one reply per unresolved thread of ours whose last comment is the author's, none for a thread the author already
   resolved. Nothing posts unattended on this path.

## Prompt template

```
Review-runner for <owner/repo>#<pr>. Flags: <--deep | none>. Mode is decided by fetch-context.sh.
Follow your agent definition ($BATON/agents/review-runner.md): pr-review steps 1–4 only, write
$CTX/triage.json (+ traps.json, sheet.json, ff.json, request.draft.json, kb.json), return the REVIEW SHEET block with CTX/NEEDS/NOTE lines
and nothing else. Do not post anything anywhere and do not ask questions.
Run every live `gh` read as `$BATON/bin/kgh <args>`. An auth failure on one of those reads, or `kgh` exit 3 (its `gh-env` failed), is `NEEDS gh reauth`,
not `unverified`.
Extra context from the queue: <pr-scan row: prio, why-now, size, human reviews, threads/bot>.
<follow_up only: "Our previous review is on head <sha7>; build the Addressed/Outstanding/Superseded/Reversed ledger first from prior.json and delta.patch.">
```

## What comes back, and what the main session does with it

| Returned line | Main session action |
|---|---|
| `REVIEW SHEET …` table | Print it verbatim as the 5a overview on first display, then start the 5b loop from `$CTX/triage.json`. After a compaction the block is gone: `walk.md` § 5a rebuilds it from `manifest.json` and `sheet.json` |
| `T<n> · <location> · <one line>` rows (`follow_up` / `replies_only`) | One per thread, from `$CTX/replies.draft.json`; step 7 walks that file |
| `CTX: <path>` | Everything from here on reads `$CTX/triage.json` only — never `diff.patch`, `files.json`, `reviews.json`, `threads.json` |
| `NEEDS datalake reauth` alone (the runner's early probe failed; no sheet, no `CTX:`) | Interactive: ask the user to `/mcp` reauth, then spawn the runner again for the same PR. `--unattended`: nobody can reauth, so append a `held` row with `"reason":"datalake_reauth"` for this head (the `ledger-append.sh` line of § `--unattended` step 2, reason changed): the head is then no spawn of a later tick (step 1's skip list), pr-scan shows it as "needs you (datalake reauth)", and the hold ends when the head moves or a person reviews it interactively |
| `NEEDS datalake reauth (#…)` | Ask the user to `/mcp` reauth, then spawn **one** follow-up runner: "re-verify findings #… in `$CTX`, rewrite their `evidence`, return the changed rows" |
| `NEEDS gh reauth` | A permitted live `gh` read was unauthenticated (a named reason like `datalake reauth`, not an `env-init` fact hand-back): tell the user to fix `gh` (native login, or `github.sandbox_token_prefix`), then spawn **one** follow-up runner for the same PR |
| `NEEDS fetch failed — …` / `<other>` | Resolve it (usually a `gh` failure — a failed call is not an empty PR; a bundle gap → fix `fetch-context.sh`), re-spawn |
| `NEEDS <system>.<kind> <name>` (the fact-shaped form — a dotted `<system>.<kind>`, never free text: the kit-wide forked-worker hand-back) | `/env-init <system>.<kind> <name>` in this session (the user round happens here), then re-spawn |
| `IMPACT:` | Print with the overview; an undisclosed consumer change is walked like any finding, and the consumer map goes into the KB at step 8 |
| `WBD:` | Print with the overview; a `gap` the user wants settled now is a deep dive (5b) like any other line, re-presented the same way — the gate in `scope.md` § Explainability's own gate already decided whether the gap also sits in `triage.json` as a numbered finding |
| `NOTE:` | Carry into the 5c body draft (human approval present → lighter touch; stacked base → say so). A `not reviewed: <path> (<reason>)` line names a touched file the bundle could not show: say so in the body draft, never read the sheet as covering it; `not read in full:` marks a patch-only read |

## Deep lenses (step 3, `--deep`)

The security-surface gate, the lens set and the spawn (`subagent_type: review-lens`) are one rule, in
`$BATON/agents/review-runner.md` step 3; the lens brief is `$BATON/agents/review-lens.md`. The 5a overview names which
lenses ran either way.

The bundle-vs-live-read contract (what the runner may read outside the bundle, and under which named
exception) is stated once, in `$BATON/agents/review-runner.md` § Contract — read it there, never repeat it here.

## Deep dives during the walk (5b)

The user picks **Deep dive** → spawn a one-question child (`model: opus`, `general-purpose`) with the
`$CTX` path and the exact question; it reads whatever it needs (`diff.patch`, `git show`, SQL) and
returns ≤ 10 lines with evidence named. The main session re-presents the item as `vN` in the next batch.
Under `--dive-all` (`walk.md` § 5b) there is no user question: each child gets "does #n hold as written:
re-grade STOP/WARN/NIT/withdrawn, evidence named, refuting check run", and the main session writes the result into
`triage.json`. The runner itself is not re-used for deep dives — it has returned and its context is gone.

## `--auto` (trivial PRs flagged `A` by pr-scan)

The whole contract — classes, gate, spawn, modes, ledger, fallback — is `reference/auto-approve.md`.

## `--unattended` (direct review requests flagged `C` by pr-scan)

Chains `pr-scan` straight into a posted review with no hand-off — opt-in, off by default
(`auto_comment.mode` in `.context/state/pr-review/config.json`: `mode` off/shadow/live, `prios` —
direct requests (`[1]`) by default, `on_stop`, `max_per_tick`). Unlike `--auto`, this is **not** a
shortcut on the review: steps 1–4 run in full (`--deep` included, when the row is over `deep_lines`).
Only steps 5–6 (the interactive walk and the Submit prompt) are skipped, and only for a `COMMENT` event —
or, on a clean sheet under `auto_comment.approve_on_clean`, an `APPROVE` (step 2a).

1. **Spawn.** The normal **`review-runner`** child (§ Spawn above, not `auto-runner`) — one per `C` row,
   up to `auto_comment.max_per_tick` per tick. Skip a row whose ledger already carries `auto_commented` /
   `shadow_comment` / `auto_approved_clean` / `skipped` / `held` / `uncertain` / a blocking `post_failed` (row-state.py 5d) for this exact head (`shadow_approve_clean`
   alone is not one — it always sits beside the `auto_commented` row of the COMMENT it rode on), so a quiet queue does not re-spawn a runner
   every tick. The user's own PRs never arrive as `C` rows — `pr-scan` excludes every row whose author is the
   login, for every prio, before it ever reaches the `C` gate; they take this path only when the user asked for
   reviews of their own PRs, each named by the session itself, with `PR_REVIEW_ALLOW_OWN=1` exported for the
   submit (COMMENT only — `SKILL.md` § Unattended auto-COMMENT path).
2. **Post: one script call.** `bash $BATON/skills/pr-review/scripts/post.sh $CTX` decides the event from
   `triage.json`, `sheet.json` and the config, checks every anchor against `diffs/`, previews and submits in one
   `submit-review.sh post` run (the clean gate runs once), appends the ledger, writes the KB bullets and last-hit marks, the ledger's `kb_flush` row
   and the self-assessment line, removes the bundle and prints one line (`posted COMMENT 2 inline - <url> - KB +1`); relay that
   line. The decision table, the inputs it reads (`request.draft.json` is the runner's draft) and its exits are the
   `post.sh` header, the one home; this file keeps no copy. No `AskUserQuestion`: that is the "no hand-off" this path
   exists for. The event is `COMMENT` (an empty one is refused), or on a clean sheet under `auto_comment.approve_on_clean`
   `live` an `APPROVE` (2a); never REQUEST_CHANGES. What each submit exit means: the code table in the `submit-review.sh`
   header (the `reply-threads.sh` header for step 7 replies), the one home of the codes.
   - **An exit 2 that names the body** (over 300 characters beside inline comments, "Not checked" next to a CI phrase, or an
     APPROVE body over 3 lines or 300 characters) posts nothing and writes no ledger row: beside inline comments, move the
     unanchored body text of `request.draft.json` into inline comments once, each also an anchored finding in `triage.json`
     (the draft must match its triage, the `post.sh` header), and run `post.sh` again; if it still refuses, or on an APPROVE body, append
     a `held` row with a `reason` for the head and leave the PR to the interactive walk (pr-scan labels it "needs you (body refused)"):
     `printf '%s\n' '{"repo":"<o/r>","pr":<n>,"head":"<sha>","status":"held","reason":"body_refused","ts":"<iso utc>"}' | bash $BATON/skills/pr-review/scripts/ledger-append.sh "${PR_REVIEW_HOME:-$(python3 $BATON/context-db/bin/kit_profile.py context)/state/pr-review}/ledger.jsonl"`
     (`ledger-append.sh` keeps an extra field such as `reason`, and refuses a row without a non-empty `repo`, a numeric `pr` and a
     non-empty `head`; its header lists its exits).
   - **A `pending APPROVE` line** (the clean gate refused only because required checks are still running, `mergeable_state`
     `unstable` or `blocked` meanwhile counting as the same cause; `submit-review.sh` wrote the `clean_pending` row) keeps the bundle: the next tick runs `post.sh` on it again (`sheet.json` is bound to the
     head, so no new runner is spawned; a `clean_pending` row is not a skip). The bound on that retry and the permanent
     refusals (dismiss stale reviews off, a red check, an unresolved thread, `dirty`/`behind`, a `blocked` the pending checks do
     not explain) are the `submit-review.sh` header; on a permanent refusal `post.sh` posts the one-line `COMMENT` (the draft's
     scope line, no inline comment). Never post a plain APPROVE by hand: that skips the required-check, dismiss-stale and thread checks.
   - **`pending: <check names>` (exit 16)**: the sheet has no finding and a required check on the head is still running (with
     `approve_on_clean` not `live`; the `live` path's own wait is the `pending APPROVE` line above). Nothing is posted and no row is written:
     the bundle stays. Wait until the named checks finish, then run `post.sh` on the bundle again; a check that ends red goes
     back to the runner (fetch again, new runner), never to a COMMENT that says nothing found. A finding keeps its COMMENT.
     With `approve_on_clean` `live` the same hold covers the one-line COMMENT after a permanent approve refusal, except past
     `auto_comment.approve_pending_hours`. The script holds without a time bound: a named check still not finished after
     `auto_comment.approve_pending_hours` (default 6) is reported to the user by the caller, who decides.
   - `sheet.json` `needs` gates only the APPROVE (the clean gate); a COMMENT posts whatever the sheet needs.
   - **Any STOP** → `on_stop` (config): `hold` (default) — post nothing; `post.sh` appends ledger status `held` for
     this head (via `ledger-append.sh`, the same append path `shadow_comment` uses — see the exit table in its header)
     so the next tick does not spawn a runner on the same head again, then the row stays an ordinary queue row
     for the next interactive `pr-review` walk. `comment` — post the COMMENT review
     anyway, the STOP finding inline plus one decision line "Blocking: <X>." as the body (rule 2, `review-writing.md` § Body; still never APPROVE/REQUEST_CHANGES
     — the event is always `COMMENT` on this path, whatever `on_stop` says). `request_changes` is
     accepted as a config value but **not implemented**: no standing owner decision authorises an
     unattended REQUEST_CHANGES post (`scope.md` "APPROVE is never inferred"), so the runner always falls
     back to `hold` when it sees that value — an open owner question, not a guess this skill makes.
2a. **`approve_on_clean`** (`off` default · `shadow` · `live`, beside `auto_comment.mode`, which must be `live` for any
   post). The definition of a **clean** sheet, the three modes and every refusal (exit 8) are the header of
   `$BATON/skills/pr-review/scripts/submit-review.sh`, the one home. `post.sh` builds the request (step 2; under `shadow` the COMMENT
   carries `--triage`, so the gate's verdict is ledgered beside it) and the main session relays its line. `pr-scan` drops a head carrying `auto_approved_clean` (or the shadow
   COMMENT's `auto_commented`) and counts it in `done=`; a later push on an auto-approved head comes back as `re_review`,
   never `C`.
   A clean sheet presupposes settled coverage (settled as `review-runner.md` § What the bundle could not show defines it: no `APPROVE-if-user-agrees` over an unsettled `coverage.unreadable` or a
   `files_complete` not `true`, nor over a rule file the runner did not read: `review-runner.md` step 2 is the one home of that cap); the script checks the same coverage itself, from the bundle beside the triage and the sheet's `settled_unreadable` list (its header).
3. **Modes** (same three-state shape as `auto_approve.mode`): `off` (default) — `pr-scan` still computes
   `.auto_comment.eligible` for visibility, nothing is spawned. `shadow` — the runner runs and the
   decision is computed, nothing is posted; a would-COMMENT decision logs ledger `shadow_comment` (`post.sh` writes it) and the
   main session relays its `shadow COMMENT …` line; an `on_stop: hold` decision in
   shadow mode logs `held` too, same as live's hold (§ step 2) — a STOP finding is worth surfacing to the
   next interactive walk whether or not the path would actually have posted. `live` — posts for real, per
   step 2.
4. **Logging.** Same ledger as `--auto`: `$PR_REVIEW_HOME/ledger.jsonl` (default `<context>/state/pr-review/ledger.jsonl`, `<context>` from `kit_profile.py context`)
   (`{"repo","pr","head","status":"auto_commented"|"auto_approved_clean"|"clean_pending"|"shadow_comment"|"shadow_approve_clean"|"held"|"uncertain"|"post_failed"|"shadow_approve_refused","ts",...}`,
   written by `submit-review.sh` for `auto_commented`, `auto_approved_clean`, `clean_pending` (on `submit` only), `shadow_approve_clean` and
   `shadow_approve_refused` (the last two beside the COMMENT's row, with its `comment_review_id`), `uncertain` (an exit 7 whose POST got no review id, any `submit`)
   and `post_failed` (an exit 6, or with `"transient": true` an exit 10 after a refused POST, any `submit`: the gh `rc` and the first
   200 characters of the error; when the rows block the head, row-state.py 5d, pr-scan shows `needs you (post failed)` and starts
   neither unattended path on it), every row after the POST through
   `ledger-append.sh`; by `post.sh` via `ledger-append.sh` for `shadow_comment` and `held`, by the main session for a `held` row with a `reason`).
   After every post or shadow decision `post.sh` also appends one `kb_flush` row (`event`, `comments`, `traps_hit`, `kb_added`;
   `event` starts with `shadow` when nothing was sent): the review's counts, never a decision on the head.
5. Step 8 KB write-back still runs for every row this path posts or shadow-decides: `post.sh` writes it.
6. Kill switch: `auto_comment.mode: off` (stops the whole path); `approve_on_clean: off` (back to `COMMENT`
   only). Never REQUEST_CHANGES on this path, and never APPROVE outside the clean-sheet gate (2a), whatever
   the sheet recommends.

## `--local`

Runs steps 1–4 in the main session instead. Only for a session that exists for this one review and
ends after it (`scope → flush → end`); never in the `pr-scan` monitor session.
