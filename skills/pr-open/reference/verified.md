# Verified — the three accepted shapes, and what `verified.py` checks

Loaded from `SKILL.md` § Verified. `verified.py` (this directory) is the mechanical half — `run` fills the
block, `check` refuses a bare claim and a stale recorded head. It reuses `evidence_check.py`'s evidence-shape
regexes (`CLAIM_SEP`, `has_evidence`, `CMD_OUTPUT` — `docs/engine-cli.md` documents that tool's own CLI) rather than
re-implementing them; neither tool asserts a claim is *true*, only that it carries real output, a URL, or a
PR/commit reference instead of a bare assertion.

## The three shapes a `## Verified` section may hold

**1. A declared command ran (`verify.repos.<owner/repo>.cmd` is set).** `verified.py run` prints this
verbatim; paste it under the `## Verified` heading as-is:

````
Command: `make -C context-db ci` (timeout 300s)
Head: `a1b2c3d4e`
Exit: `0`

```
<last 15 lines of stdout+stderr, colour codes stripped, ≤ 1200 bytes>
```
````

A non-zero `Exit:` (or `Exit: `timeout``) is not hidden or retried — `pr-open` opens the PR as a draft, keeps
the failing tail, and says so in its one-line report. `check` prints `FAILED EXIT <value>` and exits 3 for it,
unless `--allow-failed` is given; `pr-open` passes that flag only when its own verify command failed (the draft
case). `check` also refuses this shape when the fenced block is empty — a `Command:`/`Exit:` pair with no
pasted output is the same bare claim as free prose, just dressed up. The block exempts only its own lines
(`Command:`, `Head:`, `Exit:`, the fence); any other line beside it is judged on its own.

The fence around the tail is longer than the longest backtick run the tail itself contains (minimum three
backticks) — `verified.py run` picks it, so a stray ` ``` ` line in a tool's own output can never close the
block early. `check` tracks the opening fence the same way and only treats a `## ` heading, the footer, or a
diagram-plan marker as the section's end when it is outside a fence — one inside the tail (part of the
command's real output) is left alone.

**2. No declared command.** Cite every command the session actually ran, one line each, in
`evidence_check.py`'s own `` `cmd` → `output` `` shape:

```
## Verified
- `pytest -q` → `12 passed in 1.03s`
- `ruff check .` → `All checks passed!`
```

Any of `evidence_check.py`'s other evidence shapes also passes a line (a URL, a `#<n>` / `owner/repo#<n>`
reference, a 7–40-char hex commit with at least one digit and one letter), but only in the tail after the
` · ` separator: `- builds · https://example.com/run/1` passes, `- tests pass for #790` does not — a number,
URL or word inside the claim never counts. `check` hands each line to `evidence_check.py`'s `has_evidence`
(or its `CMD_OUTPUT` shape), so the shape rules live in exactly one place, and judges each line alone.

**3. Nothing ran.** `Not verified locally: <reason>` — one line, a real reason (no network access here, the
repo has no test suite yet, …). This is an honest limit, not a claim, so `check` never asks it for evidence —
but it exempts only its own line: a `- all tests pass` below it is still bare.

Anything else — "tests pass", "looks good", a checklist with no output — is a bare claim. `check` names it on
stderr, `verified: <line>: <claim>`, exit 3, the same style `evidence_check.py` uses for a bare `**Verified**`
claim in a ticket comment.

## `check`'s gates

```
verified.py check <body-file | -> [--allow-failed] [--pr <owner/repo> <n>]
```

0. **Exact heading.** A line starting with `## Verified` that is not exactly that (`## Verified how`) exits 3 and
   is named; `done_when.py coverage` reads the exact heading only, so a near miss must not pass here.

1. **Bare claim.** Every line in the `## Verified` section is judged alone and carries evidence (shape 2), or
   is exempt for its own sake: the `Not verified locally:` line, a `Head: <sha>` line, or a declared-command
   block (shape 1: its `Command:`/`Exit:` lines and its closed, non-empty fenced tail, each block with its own
   tail). A block line is exempt only when its value has the block's shape (`Head:` a 7-40 hex sha,
   `Exit:` a number or `timeout`, `Command:` a command in backticks, which may itself hold backticks, as `run` prints it); any other line with such a prefix
   (`Head: all other suites pass`) is a claim, and a fence that is no block's tail exempts nothing. A body with no `## Verified` heading at all passes too — this tool checks claim shape,
   never whether the section exists. The section ends at the next `## ` heading, the body's mandatory
   footer line (`` session `<name>` ``), an HTML comment line (the `<!-- diagram-plan: … -->` marker can
   also follow the footer), or end of text — whichever comes first, blank lines ignored — so a `##
   Verified` section that happens to be the body's last heading never swallows the footer into its claim
   shape.
2. **Stale head** (only with `--pr`, only when the section carries a `Head:` line — shape 1, or the provenance spelling, bare or backticked, with or without the final period; the first such line is the recorded head, and a `Head:` line `check` cannot read is named on stderr, exit 3, never skipped silently). Compares the
   recorded sha's first 9 characters against `gh api repos/<owner/repo>/pulls/<n> --jq .head.sha`'s own first
   9 — `pr-merge.sh`'s `head_of` display width. A mismatch prints `STALE <old> → <new>`, exit 3: the worktree
   moved since the command ran, so the pasted output no longer speaks for the pushed head. Re-run `verified.py
   run` and re-paste, the same turn the diagram check's `DRIFT` would get fixed in.

## Provenance, and the lines that fail now

Which head a line ran at goes on a line of its own: `Head: <sha>` (7-40 hex, bare or backticked, optional final
period), outside a block too. That is the one spelling; a prose sentence ("Every line ran at head `x`.", "Head
`x`.", "At x:") is a claim without evidence and is refused — put the sha in the line's own tail instead
(`- DW-1 · `cmd` → `output` at <sha>`) or on a `Head:` line. A `` `cmd` → `output` `` line may carry a
parenthesis before the arrow (`` `make ci` (on 35c30b2, main merged in) → `ok` ``).

An `Exit:` line whose value is not exactly `0` prints `FAILED EXIT <value>`, whatever follows it on the line;
trailing prose never rescues it. `--allow-failed` is for the draft that `pr-open` step 1 opens when its own verify
command failed, and for nothing else.

## Optional sections

`## Not in this PR` and `## One honest limit`, each at most 3 lines (the cap is the section itself),
directly after `## Verified`. Neither is checked by `verified.py` — they are prose, not evidence claims.
`## One honest limit` also carries every due `Assumed:` line (revisit: pr-open) still open on the
session (`docs/assumptions.md`); those lines follow the 3-line limit and do not count toward it — at
most 4, since more means the session should have asked earlier.

## `DW-<n>` lines — which ticket criteria the section proves

A ticket whose `## Done when` carries ids (`- [ ] DW-<n> <criterion> · check: …`) is answered line by line:
`- DW-<n> · <evidence>` under `## Verified` (`DW-1, DW-2 · <evidence>` when one proof covers both), the evidence in
`evidence_check.py`'s shapes above, so `check` passes them like any cited line. `done_when.py coverage --ticket <file>
--body <file>` (`docs/engine-cli.md`) then prints `DONE WHEN: covered` (exit 0) or `DONE WHEN: gap DW-n[, …]` (exit 3).
The rule: an id is covered when a `## Verified` line cites it with an evidence item, or a `## One honest limit` line
reads `DW-<n> · <why it is not verified>` (covered with a limit: stated, not proven, and named on stderr). A Verified
line with a bare claim, an id mentioned only in prose, or an id inside a fenced tail never covers. An id the ticket
never defined is named on stderr and changes nothing. A ticket without ids exits 1 and is skipped.

**One PR, several tickets.** When the PR closes two tickets whose ids collide (both carry `DW-1`), qualify each line
with the ticket's key as the body writes it — `- DW-1 (#654) · <evidence>` beside `- DW-1 (#650) · <evidence>`, the
same `DW-<n> (<key>)` shape in `## One honest limit` — and run `coverage` once per ticket with `--key <key>`: a line
qualified with another key is ignored, an unqualified line counts for every ticket. The qualifier sits before the
` · `, so its `#654` is never the evidence; the tail still needs a shape of its own. Without `--key` every line
counts and the keys the body uses are named on stderr — the reminder that one run proved nothing per ticket.
