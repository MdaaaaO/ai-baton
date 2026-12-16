# walk.md — the preflight answer (0b), the main session's walk, post and thread replies (steps 5–7)

§ 0b is loaded from `SKILL.md` step 0b; the rest from `SKILL.md` § 5 when the runner's sheet comes back. Everything here runs in the main session: the
user decides, the post carries their login. Read `$CTX/triage.json`, never the diff.

## 0b. Preflight — what each answer does

`preflight.sh` prints one `preflight:` line for a person to read (header: the facts, the reads it shares with `trivial-check.py`
and `pr-scan.sh`, and where they differ); it writes nothing and decides nothing. After the claim check of step 0 and before the
runner spawns, the main session prints the line and acts on the exit status:

| Exit / flag | Meaning | What the main session does |
|---|---|---|
| 0, `flags=none` | read complete, nothing to ask | go on to the spawn |
| 0, `merged` · `closed` | no review is possible or useful | ask: **Skip (Recommended)** · Review anyway |
| 0, `draft` | not ready | ask: **Skip (Recommended)** · Review anyway; a draft kept goes on the 5a `RECOMMEND` line |
| 0, `own-pr` | the user's own PR; the submit refuses it (exit 8) unless the user asked for it | ask: **Skip (Recommended)** · Review anyway (only on the explicit ask of SKILL.md "The user's own PRs") |
| 0, `already-reviewed` | the user has a review here and is not requested by name | ask: **Review anyway (follow-up)** · Skip |
| 0, `team-only` · `not-requested` | not requested by name | ask: **Skip (Recommended)** · Review anyway |
| 0, `human-approved` · `human-approved-stale` | a human approved (stale: on an older head) | ask: **Review anyway** · Skip; the sheet takes the lighter touch of 5a |
| 4, `unknown: <fact>` lines | a read failed or a field was missing | name the fact, ask: Retry · Review anyway · Skip; never read it as "no flags" |
| 2, 3, or any other status | usage, no GitHub login, script not found | stop and show the stderr; never go on as if there were no flag |

Several flags make one question that names them all. A Skip records nothing (the preflight writes no ledger row) and releases
the claim taken at step 0 (`session-register … CLAIM=<owner/repo>#<n>:none`). "Review anyway" goes on to the spawn with the claim held.

## 5. Triage — overview, then walk every finding with the user (in the terminal, not on GitHub)

Same shape as `notion-page-review` (docs/carousel.md): an overview first, then **one `AskUserQuestion` per batch
of 4 findings**, so the user approves, rewrites, deep-dives or drops each item before anything is posted. Numbers
are assigned once and never change — the user refers to "#3" later.

**5a. Overview** (plain text, before the first question):
```
REVIEW SHEET <repo>#<pr> @ <head7> · mode <mode> · <author> · <title> · +A/-D F files
bot: <assessment> · humans: <…> · checks: <…> · traps checked: <n> (<hits>)
[lenses: design, failure modes, verification[, security (<reasons>)][ · security gate failed: <reason>]]   ← only on `--deep`
[<System> enrichment: n/a in this environment]   ← one per skipped gate
| # | sev | class | file:line | finding (one line) |
…
RECOMMEND: COMMENT | REQUEST_CHANGES | APPROVE-if-user-agrees[ · draft]   ← the main session appends ` · draft` to the runner's RECOMMEND line when the user kept a draft flagged at 0b
```
The `bot:` field is the verdict of the repo's review bot (`kit_profile.py review-bot <o/r>`; omit it when that prints an empty line). An environment gate whose
`systems.<x>` flag is false gets its one `<System> enrichment: n/a in this environment` line — never an improvised
substitute. Order: STOP → WARN → NIT, file order within a severity. PR and tracker keys as clickable links
(`tracker.url_template`); numbers in the table, not prose. On first display print the block the runner returned,
verbatim (`runner.md` § What comes back; the one addition is the ` · draft` of the RECOMMEND line, § 0b). The runner has already written the sheet to
`$CTX/triage.json` (`[{n, sev, class, path, line, side, finding, evidence, comment, decision:null}]`), never read the diff.
After a compaction the returned block is gone: rebuild the header from `manifest.json` (repo, pr, head, mode, author,
title, sizes; the PR linked through `pr_meta.html_url`) and `sheet.json` (`lenses`, `wbd`, `note`, `recommend`), the
table from `triage.json`. The loop survives a compaction only if the decisions land in that file after every batch. A PR a human already approved with green checks gets a lighter touch (drop nits per the NIT floor;
in the body only on an interactive APPROVE under thread resolution, `review-writing.md` § Body rule 10).

**5b. The loop** — `AskUserQuestion`, 4 findings per call, sheet order:
- `header`: `"#<n> <sev>"` (≤ 12 chars; a revision becomes `"#<n> v2 <sev>"`).
- `question`: `file:line · <class>` line, blank line, `Finding:` one or two sentences with the evidence named
  (what was run / read to establish it), blank line, `Proposed inline comment:` the exact text in quotes, blank
  line, `Post this? (a wording change or a question goes in the free-text row)`.
- options, always these four, in this order: **Post (Recommended)** · **Deep dive** · **Body only** (drop the
  inline anchor, one softened line in the review body) · **Skip**. For a finding you recommend dropping yourself,
  put **Skip (Recommended)** first instead.
- **Deep dive** = the user wants more before deciding. Spawn the one-question child (`runner.md` § Deep dives
  during the walk; it runs the SQL under `systems.datalake`, reads the source at the tag, whatever the question
  needs) and print its answer of at most 10 lines, evidence named. The main session reads no bundle file itself.
  **Re-present the item as `vN` in the next batch** with its severity re-graded (up, down, or withdrawn). A deep
  dive can also be the user's question about the code itself; send it the same way, the re-presented item then
  says what changed (nothing is fine).
- **`--dive-all`** (or `walk.auto_dive` in `.context/state/pr-review/config.json`: `none` default · `warn` · `all`;
  the flag means `warn`): before the first `AskUserQuestion`, spawn one deep-dive child per STOP and WARN finding
  (per NIT too when `all`) in parallel, in one turn, with the recipe of `runner.md` § Deep dives during the walk.
  Write each re-graded result into `triage.json` and print the 5a overview after the dives return. Then walk
  every finding in sheet order: a dived one as its `vN` card (header `"#<n> v2 <sev>"`) with the re-grade stated
  in the question, the rest as v1; a finding a dive withdrew is one card with **Skip (Recommended)** first, never
  dropped unasked. **Deep dive** stays an option for a second pass. Both apply only to an interactive walk:
  `--post` skips the dives too. Without the flag or the key the walk is unchanged.
- Any answer in the free-text row = a rewrite or a redirect. Rewrite, re-present as `vN` in the next batch, never post an
  unseen rewrite. A redirect ("ask the author" — in Slack only where `systems.slack` / "open a ticket") leaves the
  loop and lands in `FF` (fast follows) at the end.
- After **each** batch: write the decisions into `$CTX/triage.json`, then ask the next batch in the same turn.
  Never post mid-loop — a GitHub review is one atomic POST (step 6).
- **The decision schema** (each finding of `triage.json`): `decision` is `post | body | skip | ff | null`. `post` = the
  inline comment as shown; `body` = Body only (one softened line in the 5c body draft, no anchor); `skip` = dropped; `ff`
  = a redirect, recorded in `walk.json` `ff_redirects`; `null` = not walked yet, or a deep dive still pending. A rewrite
  overwrites `comment` and raises an integer `v` (absent = 1, the `vN` of the header); a deep-dive answer goes in
  `deep_dive` (its at most 10 lines, as printed). `post.sh --interactive` refuses a finding still `null`.

**5c. Close the loop** — one last `AskUserQuestion`:
- `question`: the counts (posted / body-only / skipped / deep-dived), the **body draft** in full, as `review-writing.md`
  § Body allows it (empty, one decision line, or the unanchored findings; no overview, no verdict paragraph, no numbered findings, no FF pointers), and the recommended event with its reason per `scope.md`
  § Event recommendation.
- options: the recommended event first, flagged `(Recommended)`, then the other two of **COMMENT** ·
  **REQUEST_CHANGES** · **APPROVE**. Each description states its consequence: the choice posts nothing, it goes to the § 6
  Submit / Abort preview. COMMENT as a comment, blocks nothing; REQUEST_CHANGES as a change request, blocks the
  merge where reviews are required until re-reviewed or dismissed; APPROVE as an approval, counts toward required
  reviews while other gates still apply. APPROVE / REQUEST_CHANGES are never inferred (`scope.md`). A free-text answer is an
  edit of the body: redraft, show it, ask 5c again.
- On the answer, write `$CTX/walk.json`: `{"event": "<the chosen event>", "body_draft": "<the body as shown>",
  "ff_redirects": [{"n": <n>, "to": "<ask the author | open a ticket | …>"}]}` (its three keys; `ff_redirects` is `[]` when
  nothing was redirected). With `triage.json` it is all a resumed session needs to post.
- **Re-review watch** — after the post (step 6) and the flush, when the event was COMMENT or REQUEST_CHANGES and at least one finding was posted, ask once: "Watch this PR for a re-review?" Never after a clean APPROVE. On yes, arm
  `Monitor({command: "bash $BATON/skills/pr-scan/pr-scan-monitor.sh --every 1800 --pr <owner/repo>#<n>", timeout_ms: 1800000})` and re-arm the identical call on each expiry while the PR is open
  (`$BATON/bin/kgh pr view <n> --repo <owner/repo> --json state`) and no APPROVE of ours stands. The watch only reports and posts and approves nothing itself: one `PR QUEUE` line for a new head or an author reply
  (also `PR SCAN ERRORS` / `PR SCAN FAILED` lines). A row the watch announced counts as seen in the queue (the loop marks it, as a full tick does). On a `PR QUEUE` line run this skill on the PR in `follow_up` mode.
  The watch ends when the PR merges or closes, a clean APPROVE lands, or the person says stop. When `.scan-monitor.lock` is held (`another pr-scan-monitor.sh already watches`, exit 3), say so in one line and arm nothing;
  if that loop is this session's own watch, stop the running Monitor first, then re-arm it once with every watched `--pr` key instead.
- `--post` (or "review and post") skips 5b/5c **only** for a COMMENT with no STOP finding; the overview is still
  printed. It records the decisions the walk would have: `post` for a finding with a `path` and `line`, `body` for one
  without (the runner's draft body already carries its text), and `walk.json` with `COMMENT` and
  the body of the runner's `request.draft.json`.

## 6. Post exactly one review

Before an interactive APPROVE with a NIT, read the base ruleset: `gh api --paginate "repos/<o>/<r>/rules/branches/<base>?per_page=100"`
(the call `submit-review.sh`'s approve_on_clean gate makes). A `pull_request` rule with `required_review_thread_resolution: true` puts
the NIT in the body, not inline (`review-writing.md` § Body rule 10).

`post.sh` builds `$CTX/request.json` from the walked decisions (event and body from `walk.json`, one inline comment per
`post` finding, its `comment` at its `path`/`line`/`side`, and its `start_line`/`start_side` when the finding carries a range), checks every anchor against `diffs/` (`line` is the line
number in the **new** file for `RIGHT`, old file for `LEFT`; it must be inside a hunk or GitHub rejects the whole
review — nothing half-posts), and runs the preview:
```sh
bash $BATON/skills/pr-review/scripts/post.sh $CTX --interactive
```
Show the preview (event, anchored comments, body, digest) — every item in it was approved in 5b/5c, so this is a
last look, not a second triage. An exit 2 for an anchor or a shape names the comment: fix that finding's `line` or
`comment` in `triage.json` (a changed text is a rewrite, re-presented as `vN` in a one-card 5b batch), then preview
again; never submit around it. A `warning:` line on stderr (a comment over 350 characters, a sentence over `max_sentence_words`) is advice, not a refusal: rewrite as `vN` or post as is. One `AskUserQuestion`: **Submit (Recommended)** · **Abort**. On Submit:
```sh
bash $BATON/skills/pr-review/scripts/post.sh $CTX --interactive --confirm <digest>
```
It submits, then writes step 8's KB lines (`kb.json`, the runner's; drop a line whose finding the walk skipped before Submit), the last-hit marks, the ledger's `kb_flush` row and the self-assessment line, removes the bundle and
prints `posted <event> <n> inline - <url> - KB +<n>` (exit 12: posted, the flush lines printed are still to write).
The walk itself (5a–5c, the batches, the options, the 5c question) is unchanged. The post step at its end is not: it
goes through `post.sh --interactive`, which needs the bundle's `sheet.json`, `bundle.json`, `triage.json` and manifest for
the head under review, so a bundle made by an older runner is refused with one line that says to fetch again.
The script refuses a closed/merged PR (set `PR_REVIEW_ALLOW_CLOSED=1` for a post-merge **COMMENT** with inline
anchors; never APPROVE/REQUEST_CHANGES post-merge — a PR can merge mid-walk), an unattended COMMENT on the user's
own PR (set `PR_REVIEW_ALLOW_OWN=1` only when the user asked for their own PRs to be reviewed; COMMENT only), a moved head, a digest mismatch, a
path outside the diff, an anchor outside its file's patch, a request the preview cannot show in full (a key or value
outside its closed shapes), a lint-exempt path GitHub's file list does not hold, and a second submit of the same digest
(the full list: its header); it appends `reviewed` to the ledger and prints
`status: submitted · review <id> · url`. `uncertain` (exit 7) and `failed` (exit 6): the `submit-review.sh` header says what each means and what to do (a rejected request is usually a line outside a hunk). The body gets no footer (config `footer` is empty by owner
decision — attribution text only costs the reader) and the marker `<!-- pr-review:v1 head=… base=… by=<login> -->`
— that marker is how the next run knows the mode.

## 7. Thread replies (follow_up / replies_only)

The runner wrote `$CTX/replies.draft.json` (shape: `agents/review-runner.md` step 6; the `T<n>` rows of its
return); read that file, never `threads.json` (the never-open rule of
`runner.md`). With `threads_complete: false` (the runner's `NOTE:` says so) reply to nothing and resolve nothing.
Otherwise run the **same loop as 5b**, 4 threads per `AskUserQuestion`:
- `header`: `"T<n> <role>"`, `<role>` is the draft's `role` (`author`, `bot` or `reviewer`, inferred by the runner; never a login: the limit is 12 characters; a thread whose last comment is ours has no row); `question`: thread location + what `last_said` quotes (≤ 3 lines), blank line,
  `Proposed reply:` in quotes, blank line, `Reply?`.
- options: **Reply (Recommended)** · **Reply + resolve** (only offered where `can_resolve` is true and the point is
  settled — otherwise omit it) · **Deep dive** · **Skip**. A free-text answer = rewrite → `vN` next batch.
- Decisions land in `$CTX/replies.json` after every batch
  (`{"head":"<the head sha of the fetch this walk runs on>","replies":[{"thread_id":"PRRT_…","body":"…","resolve":false}]}`; `reply-threads.sh` exits 3 on another head). A `replies.json` without a `head` (drafted before the key existed) is never posted: re-draft it from `replies.draft.json` on the current head; and show the person any `note:` line `reply-threads.sh` prints on stderr; preview with `reply-threads.sh`, show the
  digest, submit on the user's go. This loop keeps its state in `replies.json` (5b in `triage.json`) and writes
  no ledger line per answer (`docs/carousel.md` § After the answer). The script refuses `resolve:true` on any thread we did not open
  (`dont-resolve-threads-pending-a-third-party`), and a reply to a thread we already answered ("already replied";
  `"again": true` overrides) — the rules and exits are the `reply-threads.sh` header.
