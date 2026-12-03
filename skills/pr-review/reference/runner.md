# runner.md — delegating steps 1–4 to the review-runner child

Why: the session holding the review queue is long-lived (`/loop 2h /pr-scan`), and everything it
reads is re-billed on every later tick. A PR snapshot is 20–100K tokens; three of them make the
"compacted giant" `WORKSPACE.md` § Cost & context hygiene warns about. So the diff, reviews, threads and
the verification round-trips live in a child that dies after the review, and the main session keeps
only the sheet, the walk with the user, the post, and the KB write-back.

## Where each step runs (cost model, 2026-09-19)

| Steps | Runs in | What enters the main prefix |
|---|---|---|
| 1–4 snapshot · KB · review pass · verification (+ 4b) | **`review-runner` child** — Opus `effort: medium`, ≤ 60 turns, no CLAUDE.md. The steps live only in `$BATON/agents/review-runner.md`; it works from the **bundle** `fetch-context.sh` writes plus the named exceptions in its § Contract | its return only: the 5a overview + `CTX:` / `NEEDS` / `NOTE:` lines (≤ 3K tokens) |
| `--auto` trivial-PR pass | **`auto-runner` child** — Sonnet, ≤ 15 turns (`reference/auto-approve.md`) | `AUTO:` / `CTX:` / `NEEDS` lines |
| `--unattended` auto-COMMENT pass (opt-in) | same `review-runner` child — no shortcut on the review itself | its return only, same as 1–4 |
| 5 walk · 6 post · 7 replies | **main session** — AskUserQuestion needs the user; the post carries their login | `$CTX/triage.json`, `request.json` / `replies.json`, the script previews |
| 5b deep dives | one-question `opus` `Agent` spawned from the main session | its ≤ 10-line answer |
| 8 KB write-back | main session, sourced from `triage.json` `evidence` + the walk decisions | the KB's traps slice (any `##`/`###` heading containing "traps") |

The main session never opens `$CTX/diff.patch`, `files.json`, `reviews.json` or `threads.json` itself; if a walk
question needs them, that is a deep dive (a child reads them). `--deep` spawns its lenses **inside** the runner (it
has `Agent`), so the main session sees one return either way. `--local` runs the runner's steps in-session — only
for a session that exists for this one review and ends after it, never in the `pr-scan` monitor session.

## Spawn (main session, after step 0 Coordinate)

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

**Before spawning for a modelling PR** (`dbt/models/**`, BI-consumed tables, data-reshaping SQL): the
main session runs one cheap `select 1` through the datalake SQL MCP. An auth
error → ask the user to `/mcp` reauth **first**, then spawn — a runner that discovers the expired token
mid-review burns its budget marking rows `unverified` and forces a second runner. Same probe for the BI
tool's MCP when step 4b will be needed and `systems.datalake` is true: `python3
$BATON/context-db/bin/kit_profile.py get datalake.mcp_tools.probe` names the one tool this environment's
connector exposes for a cheap listing call (never a query); unset or unavailable → say so in the prompt
so the runner writes `not assessed` instead of trying.

The runner works from the **bundle** `fetch-context.sh` writes (`head/`, `base/`, `diffs/`, `bundle.json`,
`kb-traps.md`) — it should not spend turns on `gh api contents`, `git show` or CI logs. If a returned sheet
shows it did (many `gh`/`git` calls in its transcript, or `NEEDS fetch failed`), that is a bundle gap to
fix in the script, not a prompt to repeat. A file left out on purpose is a line in `skipped.tsv` (`size: <n> bytes` over
`bundle_blob_max_kb`, `size: ~<n>KB` over the older line-count cap `bundle_max_kb`, `glob:` from `bundle_skip_globs`, `cap:`, `fetch-failed:`): its diff is still in `diffs/` and
`diff.patch`, and `files.json` carries no `patch` field.

## Prompt template

```
Review-runner for <owner/repo>#<pr>. Flags: <--deep | none>. Mode is decided by fetch-context.sh.
Follow your agent definition ($BATON/agents/review-runner.md): pr-review steps 1–4 only, write
$CTX/triage.json (+ traps.json, sheet.json, ff.json), return the REVIEW SHEET block with CTX/NEEDS/NOTE lines
and nothing else. Do not post anything anywhere and do not ask questions.
Prefix every live `gh` read with `eval "$(python3 $BATON/context-db/bin/kit_profile.py gh-env)" &&` in the same
command (an export does not survive into the next Bash call). An auth
failure on one of those reads is `NEEDS gh reauth`, not `unverified`.
Extra context from the queue: <pr-scan row: prio, why-now, size, human reviews, threads/bot>.
<modelling PR: "Modelling PR — the datalake data pass and the 4b stakeholder-impact map are mandatory; write impact.json.">
<follow_up only: "Our previous review is on head <sha7>; build the Addressed/Outstanding/Superseded/Reversed ledger first.">
```

## What comes back, and what the main session does with it

| Returned line | Main session action |
|---|---|
| `REVIEW SHEET …` table | Print it verbatim as the 5a overview, then start the 5b loop from `$CTX/triage.json` |
| `CTX: <path>` | Everything from here on reads `$CTX/triage.json` only — never `diff.patch`, `files.json`, `reviews.json`, `threads.json` |
| `NEEDS datalake reauth (#…)` | Ask the user to `/mcp` reauth, then spawn **one** follow-up runner: "re-verify findings #… in `$CTX`, rewrite their `evidence`, return the changed rows" |
| `NEEDS gh reauth` | A permitted live `gh` read was unauthenticated (a named reason like `datalake reauth`, not an `env-init` fact hand-back): tell the user to fix `gh` (native login, or `github.sandbox_token_prefix`), then spawn **one** follow-up runner for the same PR |
| `NEEDS fetch failed — …` / `<other>` | Resolve it (usually a `gh` failure — a failed call is not an empty PR; a bundle gap → fix `fetch-context.sh`), re-spawn |
| `NEEDS <system>.<kind> <name>` (the fact-shaped form — a dotted `<system>.<kind>`, never free text: the kit-wide forked-worker hand-back) | `/env-init <system>.<kind> <name>` in this session (the user round happens here), then re-spawn |
| `IMPACT:` | Print with the overview; an undisclosed consumer change is walked like any finding, and the consumer map goes into the KB at step 8 |
| `WBD:` | Print with the overview; a `gap` the user wants settled now is a deep dive (5b) like any other line, re-presented the same way — the gate in `scope.md` § Explainability's own gate already decided whether the gap also sits in `triage.json` as a numbered finding |
| `NOTE:` | Carry into the 5c body draft (human approval present → lighter touch; stacked base → say so) |

## Deep lenses (step 3, `--deep`)

Before spawning, the runner runs the deterministic gate:
```sh
python3 $BATON/skills/pr-review/scripts/security-surface.py $CTX
```
No model call — it reads `bundle.json`'s changed paths and `diff.patch`'s added lines (the per-file
patches under `diffs/` when `diff.patch` is empty). `SURFACE
<reason>[, <reason>…]` → spawn a **fourth** lens, **security**, same brief shape as the other three,
its scope line the printed reasons verbatim. `NONE` → spawn the usual three. A non-zero exit (unreadable
bundle, or added lines it could not read) → spawn the usual three and report the failure (one line, the
script's stderr) in the overview's `lenses:` line — never a silent fallback. The 5a overview names which
lenses ran either way.

Each lens is given the bundle dir and returns ≤ 12 lines of `sev · file:line · claim · what in the
bundle shows it`:
- **design & data contracts** — grain, keys, consumers, layer placement rules;
- **failure modes** — NULLs, timezones, idempotency, backfill races, write-audit-publish routing, secrets/grants;
- **verification & maintainability** — tests present and meaningful, CI coverage, docs, the slop lens;
- **security** (only on `SURFACE`) — reads only for security: the reasons line as scope (a CI workflow
  or action definition, hook/permission settings, token/credential handling, input reaching a shell or
  `eval`, a permission or grant change) — does the diff widen a grant, leak a credential, or let PR-
  controlled input reach a shell/`eval` unsanitized.

The bundle-vs-live-read contract (what the runner may read outside the bundle, and under which named
exception) is stated once, in `$BATON/agents/review-runner.md` § Contract — read it there, never repeat it here.

## Deep dives during the walk (5b)

The user picks **Deep dive** → spawn a one-question child (`model: opus`, `general-purpose`) with the
`$CTX` path and the exact question; it reads whatever it needs (`diff.patch`, `git show`, SQL) and
returns ≤ 10 lines with evidence named. The main session re-presents the item as `vN` in the next batch.
The runner itself is not re-used for deep dives — it has returned and its context is gone.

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
   `shadow_comment` / `auto_approved_clean` / `skipped` / `held` for this exact head (`shadow_approve_clean`
   alone is not one — it always sits beside the `auto_commented` row of the COMMENT it rode on), so a quiet queue does not re-spawn a runner
   every tick. The user's own PRs never arrive as `C` rows — `pr-scan` excludes every row whose author is the
   login, for every prio, before it ever reaches the `C` gate; they take this path only when the user asked for
   reviews of their own PRs, each named by the session itself, with `PR_REVIEW_ALLOW_OWN=1` exported for the
   submit (COMMENT only — `SKILL.md` § Unattended auto-COMMENT path).
2. **Decide from the sheet.** Read `$CTX/triage.json` (exactly as in the interactive path) for a STOP
   finding (`scope.md` § Classify):
   - **No STOP** → build `$CTX/request.json` with `event: "COMMENT"` (body per `review-writing.md` § Body:
     the one-line scope line "Checked: <what>, <axis>." with no finding at all (an empty COMMENT is refused), empty when every finding is anchored, else one decision line or the unanchored findings only — no overview, no numbered findings, no FF pointers), preview with `submit-review.sh preview`, then submit
     with `submit-review.sh submit … --auto-comment --confirm <digest>` — no `AskUserQuestion`, that is
     the "no hand-off" this path exists for. The script re-runs its own gate at submit time (event must
     be `COMMENT`, `auto_comment.mode` must be `live`, the live PR author must not be the login unless
     `PR_REVIEW_ALLOW_OWN=1`, which admits a `COMMENT` only) and refuses otherwise. Ledger status `auto_commented`.
     An exit 2 that names the body (over 300 characters beside inline comments, or "Not checked" next to a CI phrase) posts nothing and
     writes no ledger row: move the unanchored body text into inline comments once and preview again; if it still refuses, append
     a `held` row with a `reason` for the head and leave the PR to the interactive walk (pr-scan labels it "needs you (body refused)"):
     `printf '%s\n' '{"repo":"<o/r>","pr":<n>,"head":"<sha>","status":"held","reason":"body_refused","ts":"<iso utc>"}' | bash $BATON/skills/pr-review/scripts/ledger-append.sh "${PR_REVIEW_HOME:-$(python3 $BATON/context-db/bin/kit_profile.py context)/state/pr-review}/ledger.jsonl"`
     (`ledger-append.sh` takes any single-line JSON object, so the extra field passes).
   - **No STOP and a clean sheet** with `auto_comment.approve_on_clean` = `live` (2a): build `request.json`
     with `event: "APPROVE"`, an empty `comments` array and a ≤3-line scope body ("Checked: <what>, <axis>.", `review-writing.md` § Body), preview, then
     submit with `submit-review.sh submit … --auto-comment --triage $CTX/triage.json --confirm <digest>`.
     The script re-reads the whole definition of **clean** (2a) on the exact `--head` and refuses (exit 8,
     every reason on one line) otherwise. A refusal only because required checks are still running (nothing red, no
     other reason; GitHub reports `mergeable_state` `unstable` or `blocked` meanwhile, which counts as the same cause) is ledgered
     `clean_pending` for this head: `preview` writes nothing, so after a preview refusal that names `clean_pending` run the same
     `submit … --confirm pending` line, which refuses at the same gate and records the row once per head. The next tick runs the
     gate again (`sheet.json` is bound to the head, so no new runner is spawned; a `clean_pending` row is not a skip). The retry is
     bounded: once the head's first `clean_pending` row is older than `auto_comment.approve_pending_hours` (default 6) the refusal
     names "checks still pending after <n>h" and is permanent for that head, so a check that never reports cannot hold the tick open; a ledger the script cannot read counts as past the bound (the refusal names it, nothing is appended).
     Any other refusal is permanent (dismiss stale reviews off, a red check, an unresolved thread, `dirty`/`behind`, a `blocked`
     the pending checks do not explain): post the one-line `COMMENT`
     above (`Checked: …`, no inline comment — the stated exception to the empty-body rule: the body is never empty).
     Never post a plain APPROVE by hand: that skips the required-check, dismiss-stale and thread checks. Under
     `shadow` the `COMMENT` above is built and submitted as usual, with `--triage $CTX/triage.json` added.
   - **Any STOP** → `on_stop` (config): `hold` (default) — post nothing; append ledger status `held` for
     this head (via `ledger-append.sh`, the same append path `shadow_comment` uses — see its exit codes
     above) so the next tick does not spawn a runner on the same head again, then the row stays an ordinary queue row
     for the next interactive `pr-review` walk. `comment` — post the COMMENT review
     anyway, the STOP finding inline plus one decision line "Blocking: <X>." as the body (rule 2, `review-writing.md` § Body; still never APPROVE/REQUEST_CHANGES
     — the event is always `COMMENT` on this path, whatever `on_stop` says). `request_changes` is
     accepted as a config value but **not implemented**: no standing owner decision authorises an
     unattended REQUEST_CHANGES post (`scope.md` "APPROVE is never inferred"), so the runner always falls
     back to `hold` when it sees that value — an open owner question, not a guess this skill makes.
2a. **`approve_on_clean`** (`off` default · `shadow` · `live`, beside `auto_comment.mode`, which must be
   `live` for any post; an object `{"mode": "live"}` reads as its `.mode`; any other value makes `submit-review.sh` exit 2 and name
   the key, and `kit-health` reports it). The path is `off` → `shadow` (the COMMENT plus the gate's verdict in the ledger) → `live`. **Clean** means all of the following, re-read by `submit-review.sh` on the exact
   head (one missing read = refuse, never assume):
   - **the sheet** — `$CTX/triage.json` is `[]` (no finding of any severity, a NIT included) and the
     sidecar `$CTX/sheet.json` beside it names this repo/pr and **this head** (a sheet written on an
     earlier head is stale; `fetch-context.sh` also deletes the runner files when the head moves), with
     `recommend: "APPROVE-if-user-agrees"`, `needs: "nothing"`, `unverified_traps` and `demoted` empty (lists, counted by length; a bare `0` also reads), and
     `traps.json` carries no `unverified` row; the request has no inline comments;
   - **required checks** — the base branch's required contexts (classic branch protection, rulesets via
     `rules/branches/<base>`, the branch summary) each a completed `success` check-run or `success`
     status on the head; a required check not reported yet refuses; `skipped`/`neutral` count as green
     only for checks that are not required; any other check pending or red, a red combined status, or a
     head with no checks at all refuses. A ruleset-only branch (protection answers `404 Branch not protected`, the
     branch summary says `protected: true`) is read from `rules/branches/<base>`; only an unreadable payload (403, a 404 with
     another message, a failed rulesets read) refuses and says so;
   - **dismiss stale reviews** on the base (classic `dismiss_stale_reviews` or a ruleset's
     `dismiss_stale_reviews_on_push`) — otherwise the APPROVE would survive every later push. Off or
     unknown → live refuses with "enable dismiss stale reviews on <base>, or keep approve_on_clean:
     shadow"; shadow records the same line in its verdict;
   - **PR state** — not a draft, no unresolved review thread (outdated ones included), no reviewer whose
     latest review is CHANGES_REQUESTED, live author ≠ login, `mergeable_state` `clean` — or `blocked`
     when protection requires N approvals and fewer than N are present (the block is the missing
     approval). Any other `blocked` cannot be told apart from a signature/deployment/ruleset block, so
     it refuses and says so; `unknown` (GitHub still computing) refuses too.
   The head is re-read right before the POST (moved → exit 3, nothing posted) and the review is pinned to
   it via `commit_id`. `off` — a clean sheet posts the plain `COMMENT`, as before. `shadow` — the clean
   sheet still gets that same `COMMENT` (ledger `auto_commented`), and the script appends the gate's
   verdict beside it: `shadow_approve_clean` ("would approve (clean)") or `shadow_approve_refused`
   ("would refuse: <reasons>"); the main session reports the verdict line. An `APPROVE` request under
   `shadow` is refused. `live` — the `APPROVE` is posted, ledger `auto_approved_clean`. Any finding (even
   a NIT) keeps the `COMMENT`; a STOP keeps `on_stop`. `pr-scan` drops a head carrying
   `auto_approved_clean` (or the shadow COMMENT's `auto_commented`) and counts it in `done=`; a later push
   on an auto-approved head comes back as `re_review`, never `C`.
3. **Modes** (same three-state shape as `auto_approve.mode`): `off` (default) — `pr-scan` still computes
   `.auto_comment.eligible` for visibility, nothing is spawned. `shadow` — the runner runs and the
   decision is computed, nothing is posted; a would-COMMENT decision logs ledger `shadow_comment` and the
   main session reports "would comment on `<repo>#<n>` — <one line>"; an `on_stop: hold` decision in
   shadow mode logs `held` too, same as live's hold (§ step 2) — a STOP finding is worth surfacing to the
   next interactive walk whether or not the path would actually have posted. `live` — posts for real, per
   step 2.
4. **Logging.** Same ledger as `--auto`: `$PR_REVIEW_HOME/ledger.jsonl` (default `<context>/state/pr-review/ledger.jsonl`, `<context>` from `kit_profile.py context`)
   (`{"repo","pr","head","status":"auto_commented"|"auto_approved_clean"|"clean_pending"|"shadow_comment"|"shadow_approve_clean"|"held"|"shadow_approve_refused","ts",...}`,
   written by `submit-review.sh` for `auto_commented`, `auto_approved_clean`, `clean_pending` (on `submit` only), `shadow_approve_clean` and
   `shadow_approve_refused` (the last two beside the COMMENT's row, with its `comment_review_id`), by the main
   session via `ledger-append.sh` for `shadow_comment` and `held`).
5. Step 8 KB write-back still runs for every row this path posts or shadow-decides.
6. Kill switch: `auto_comment.mode: off` (stops the whole path); `approve_on_clean: off` (back to `COMMENT`
   only). Never REQUEST_CHANGES on this path, and never APPROVE outside the clean-sheet gate (2a), whatever
   the sheet recommends.

## `--local`

Runs steps 1–4 in the main session instead. Only for a session that exists for this one review and
ends after it (`scope → flush → end`); never in the `pr-scan` monitor session.
