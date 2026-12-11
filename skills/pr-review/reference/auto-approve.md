# auto-approve.md — the trivial-PR auto-approve contract (`--auto`)

The one home of the trivial-PR auto-approve rules (owner's standing decision 2026-09-19 — `shadow` until
`auto_approve.shadow_review_due`). `pr-review` (`--auto`), `pr-scan` (the `A` flag) and `reference/runner.md` point
here; none of them restates it. It is the one sanctioned exception to `scope.md` "APPROVE is never inferred" beside
the clean-sheet APPROVE of the unattended path (the `scripts/submit-review.sh` header, a separate contract).

## Classes

Small **docs-only** PRs and dependency **patch** bumps (minor only for dev tooling, major never) may be approved on
the user's behalf without a walk — pr-review steps 3–5 are skipped. Not eligible: lock-only PRs, stacked PRs (base ≠
default branch), Actions bumps; `docs_exclude_globs` keeps model docs and `packages.txt` / `constraints.txt` out of
the docs class; `.github/**`, `.claude/**` and CODEOWNERS are hard excludes. dependabot/renovate PRs are kept in the
`pr-scan` queue **only** when eligible (`auto_approve.bot_authors`); other bots drop.

## Two layers

1. **Gate — deterministic, no model.** `pr-scan.sh` pre-filters on size, then runs
   `$BATON/skills/pr-review/scripts/trivial-check.py <repo> <pr>` (config block `auto_approve` in
   `.context/state/pr-review/config.json`). **Ownership first**: the user (`WORKSPACE_GITHUB_LOGIN`) is a requested
   reviewer, directly or via a team in the env store's `github.owner_teams`; a `src=sweep` row never runs the gate
   ("not in the user's review scope" — a sweep row is not a review request). Then class, globs, hard excludes, size
   caps, CI green, the review bot of the PR's repo (`kit_profile.py review-bot <o/r>`) green in a repo `require_bot_review` lists (bot off there: not eligible, with that reason; a failed resolve: an error), no human CHANGES_REQUESTED, 0
   unresolved threads. A gate that errors (`error: true`, exit 3 for a setup problem such as an unset login) counts
   as not eligible and as a sweep error.
2. **Review — the Sonnet `auto-runner`** (`$BATON/agents/auto-runner.md`, ≤ 15 turns), never the Opus
   review-runner: docs claims checked against the bundle at the head ref, bump release notes read for
   breaking/behaviour notes, lockfile consistency. Zero findings → `AUTO: approve`; anything else → `AUTO: fallback`.

## The scan cache and the gate result

`pr-scan.sh` keeps a candidate's gate result (with its pull, reviews and threads) in `enrich-cache.json`, keyed by `repo#n` and
the PR's `updatedAt`; the rules are in the `pr-scan.sh` header (the one home). What matters here: an **eligible** result,
a missing one, or one that failed only on a reason that clears without `updatedAt` moving (CI, unresolved threads, a human's
changes-request) is re-run through `trivial-check.py` on every sweep, so a cached gate result never outlives a CI result.
A bot-authored row the bot rule drops keeps only a `refused` entry (the pull and its gate result), and only when every reason of the
refusal is on `CACHE_REFUSALS` (a draft, a closed state, your own PR, not your review scope, over `max_files`: each is decided by the pull alone
and only a change to the PR clears it); it stands while `updatedAt` is unchanged. A wait on the bot verdict, CI, threads, a human's
changes-request, a base refusal or an error is never kept as a `refused` entry. A full entry's other non-transient result (the bot's verdict,
a base refusal) also stands until `updatedAt` moves, which a new review or a retarget does. Any change to the
`auto_approve` block, the facts or those scripts drops the whole cache. `submit-review.sh --auto` never reads the cache: it
re-runs the gate on the exact head.

## Spawn (main session)

One `auto-runner` per `A` row whose `src` is `direct` or `team`, in parallel when several:

```
Agent(subagent_type: "auto-runner", description: "auto-review <repo>#<pr>", prompt: "
MODE: auto · CLASS: <docs|patch-bump> · REPO: <owner/repo> · PR: <n> · HEAD: <sha>
Gate output: <the queue.json .auto object> — the runner writes it to $CTX/trivial.json after `fetch-context.sh` prints `context:`.
Return the AUTO:/CTX:/NEEDS lines only.")
```

## Modes (`auto_approve.mode`) and the ledger

| Mode | On `AUTO: approve` | Ledger status |
|---|---|---|
| `off` | the gate is not run; the row is an ordinary queue row | — |
| `shadow` | nothing posted; tell the user one line "would approve <repo>#<n> — <body>" | `shadow_approve` (the row drops from later sweeps on that head) |
| `live` | write `$CTX/request.json` `{"event":"APPROVE","body":<body>,"comments":[]}`, run `submit-review.sh post … --auto` (preview and submit in one run, the head read again before the POST; `preview … --auto`, then `submit … --confirm <digest> --auto`, is valid too) **without** an `AskUserQuestion`; tell the user one line with the review link | `auto_approved` (written by the script) |

A head with a ledger `uncertain` row (an exit 7 whose POST got no review id), `post_failed` rows that block it (row-state.py
5d: one from an exit 6, or three transient ones) or a `held` row (a person's hold) is never an `A` row: pr-scan reports `.auto.eligible` false with the reason "post
uncertain on this head", "post failed on this head", "post failed 3 times (transient) on this head" or "held on this
head". A row on an older head blocks nothing. What
each submit exit means: the code table in the `submit-review.sh` header.

`submit-review.sh --auto` re-runs `trivial-check.py --head <sha>` and refuses unless the gate still passes on that
exact head and `auto_approve.mode == live`. It also refuses (exit 2) an inline comment, a body over 3 lines or 300 characters, or attribution wording, and refuses (exit 8, before any `gh` read) a bundle that cannot show every touched file (no `bundle.json` coverage record, `files_complete` not true, or a non-empty `coverage.unreadable`); handle either exit as `AUTO: fallback`. In `shadow`, append
`{"repo","pr","head","status":"shadow_approve"|"shadow_fallback","ts","reason"}` by piping the row to
`bash $BATON/skills/pr-review/scripts/ledger-append.sh "${PR_REVIEW_HOME:-$(python3 $BATON/context-db/bin/kit_profile.py context)/state/pr-review}/ledger.jsonl"` (its header lists the exits).

## Fallback

`AUTO: fallback` (any finding, any doubt) → tell the user one line "fallback: <reason>"; the PR stays in the queue as
an ordinary row and goes through the normal walk with its sheet (`shadow` ledgers `shadow_fallback`; such a row stays
an ordinary row). `NEEDS` lines are handled like any other runner's.

**Kill switch:** `auto_approve.mode: off`.
