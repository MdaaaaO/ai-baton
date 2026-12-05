# kb-writeback.md — the format and rules behind step 8 item 1

Add only **verified, reusable** facts to `.context/pr-reviews/<repo>.md` — a trap to check on future
PRs, a mechanic confirmed against the wheel/spec/data, a consumer map, a convention the repo docs do
not state. Never store the PR narrative here (the ledger row of the review holds its counts: `traps_hit`,
`kb_added`) and never anything the repo's own docs already say. A KB file has no session log: no step adds one.

Format: `- **<one-line rule>** — <how to check / why>. Verified on #<pr> (<date>). [last hit: #<pr>, <date>]`
(the last-hit mark is added by the first hit; a new bullet has none). Two optional tags follow on the same line:

- `[paths: <glob>,...]` — the trap applies only to a diff that touches one of the globs. `fetch-context.sh` keeps an
  untagged trap always, and a tagged one only when a glob matches a touched file (its name, or its previous name for a
  rename). `*` is any run of characters but `/`, `**` any run including `/`, `?` one character but `/`; a glob without a
  `/` (`*.sql`) matches the file name at any depth; `docs/` is `docs/**`. A tag that cannot be read keeps the trap (no
  closing bracket, an empty list or item, a character outside `A-Za-z0-9_.*?+@~/-`, a leading `/`, a `..` segment, two
  tags), and so does a PR whose file list is not complete (`coverage.files_complete` is not true). Tag a trap on purpose,
  when it can only fire in one place; when in doubt leave it untagged.
- `[keep]` — the archive rule below never moves this bullet.

The runner proposes these lines in `$CTX/kb.json` (`{"bullets": ["- **<rule>** — …"]}`, one line each, at most 500
characters); `scripts/post.sh` inserts each under the first traps heading after the post and skips one whose bold rule
is already in the file (its header). A line that needs more than one line, or an archive move, is written by hand.

- Put traps under a `## ` or `### ` heading that contains "traps" (case-insensitive) — `## Repo-specific traps`
  (what `make new TYPE=pr-review` writes), `## Known traps`, `## Traps`. A fact about the repo's checks, bots or gates
  (machinery) goes under `## Traps & machinery facts (checks, bots, gates)`, the template's second heading: it contains
  "traps", so the runner reads it. A KB written before this change renames its `## Machinery facts (checks, bots, gates)`
  heading to that once, by hand; until then the section reaches the runner only when a touched file name shares a word with it. `fetch-context.sh` builds the runner's
  `kb-traps.md` from those headings plus any `## ` section whose title shares a word with a touched path. A KB with
  no such heading is passed whole, headed by `TRAPS: no traps section, whole KB passed`; rename the section rather
  than rely on the fallback.
- Grep for an existing entry first and extend it rather than duplicate; a trap that fired again gets
  its "seen on" list extended, which is the signal it deserves a repo fix, and its last-hit mark set to this PR and date.
- If the file passes 30KB, move narrative sections to `.context/archive/pr-reviews-<repo>-log.md`, and also each trap
  whose last hit is older than the last 25 reviewed PRs of that repo (count the repo's `reviewed` rows in the ledger,
  newest first; a trap hit in none of them, or last hit before the 25th). Nothing is deleted: the bullet moves, whole, to
  that archive file. A bullet tagged `[keep]` never moves, and a bullet with no last-hit mark is not judged. A person or
  the interactive skill step (SKILL.md step 8) applies this rule; the unattended `post.sh` never moves a line.
- Source every fact from `$CTX/triage.json` (`evidence`) and the walk decisions — the main session
  does not re-read the diff; a fact that needs re-verification goes to a one-question child.
