# Skills and agents

Every skill the kit ships, grouped by what it helps with. A skill marked **needs `<flag>`** runs only where that
`systems.*` flag is true. Anywhere else it stops with one "not applicable here" line. Each skill's own `SKILL.md`
is the full contract. `docs/authoring.md` explains how to write a new one.

## Sessions and knowledge

- **session-register** — adds the session to the live registry (`.context/SESSION_INDEX.md`) and keeps its
  heartbeat fresh.
- **session-handoff** — flushes the context doc, indexes and stats, and writes the prompt the next session starts
  from.
- **session-retro** — forked self-check of the session against the kit: corrections, denials and rule slips, each
  judged a kit gap (offered as an issue) or a session slip (offered as a memory).
- **memory-prune** — audits the auto-memory (`MEMORY.md` and its notes) against the always-on prefix, skills and
  `.context/`; archives every original, asks once, then rewrites the notes and the index to their residue.
- **env-init** — fills or refreshes this machine's env fact store from the discovery manifests.
- **kit-setup** — scaffolds this workspace from inside a session (runs the kit's `setup.sh --personal`), once per machine.
- **kit-health** — audits the kit on this machine: frontmatter, env-value leaks, store coverage, wiring.
- **cost-report** — your Claude Code spend against the work shipped, week over week.
- **self-assessment** — writes the weekly self-assessment from `.context/` and the systems of record.
- **mission-control** — builds, checks and opens the private page that shows the store (sessions, spend, docs,
  priorities, queues, pointers) as one local HTML file; rebuilt locally, never published.

- **walkthrough** — leads you through a PR, repo area or epic (purpose, how it runs, where it breaks), then asks
  three questions in one carousel; a wrong answer re-opens the step, and only what you confirm is kept as
  `## In plain words` in the context doc.

## Pull requests

- **pr-open** — the checklist for opening a PR: diagrams derived from the diff, labels, commit style, reviewers,
  a watch.
- **pr-watch** — one low-noise Monitor per repo that surfaces only events you can act on.
- **pr-event-brief** — forked triage of one watch event, returning a brief with one recommended action.
- **pr-scan** — sweep that builds your review queue; a script renders the brief, no fork.
- **pr-review** — reviews someone else's PR with you, then posts one approved review. The body keeps the trigger,
  spawn, walk, post and KB write-back; the walk in full is `reference/walk.md`, the trivial-PR auto-approve
  contract `reference/auto-approve.md`.
- **gh-cli** — how to query GitHub with `gh` without hitting the known traps.

## Tracker

- **ticket-open** — creating a ticket: type, placement, labels, parent, a lean opening block.
- **ticket-update** — one dated delta comment per progress step.
- **ticket-close** — closing a ticket: outcome comment, close reason, linked PRs, context-doc flush.
- **ticket-carousel** — drafts and dedups a batch of candidate tickets, then walks them with you one at a
  time (Submit / Merge / Skip) before any is created.

## Docs

- **repo-docs** — writes or restructures a README and CONTRIBUTING in the house style, measured by
  `readme-check.py`.

## Swarm mode

One orchestrator session owns an epic, workers build its tickets and a verifier records each pass. The roles, the
lifecycle, the authority matrix, the message grammar and the swarm tick are one contract, [`docs/swarm.md`](swarm.md),
which every swarm skill and agent cites instead of restating it.

- **epic-discover** — the owner's epic interview in rounds: goal, constraints, risks, verification gates, caps and
  grants, written to the tracking issue, the context doc and the swarm ledger; headless, one `Decisions` block.
- **epic-decompose** — splits a discovered epic into child tickets with areas, waves and caps; refuses overlapping
  areas; ledgers the rows and asks the owner's go on the plan, and a second go on a re-plan.
- **swarm-run** — the orchestrator's tick on an approved epic: assigns its tickets to `builder` workers, drains their
  returns, integrates and verifies the PRs, writes the digest.
- **swarm-inbox** — a forked sweep for the tick: every swarm channel (outboxes, the orchestrator's inbox, tracker
  comments, PR events, due watches, chat where enabled) as one `ITEM` line each, or `NO-OP`. It never writes.
- **swarm-status** — the swarm digest at each wave end and, past `swarm.digest_hours`, when the ledger changed: the changed
  sections of shipped, blocked, decisions, spend, stalls, next and the operator lines, on the epic; one line in the context
  doc; a short chat form where enabled; and in mission-control's swarm panel.

## Capability tier — needs a system

- **sign-queue** — commits the host must sign and push: the discipline before a job and the queue that carries it. Needs `signed_commits`.
- **slack-draft** — every Slack message is a draft you send yourself. Needs `slack`.
- **alerts-sweep** — forked sweep of the Airflow alerts channel. Needs `airflow`, `slack`.
- **aws-sso-login** — AWS access through the SSO device-code flow. Needs `aws_sso`.
- **dbt-sqlfluff-fixes** — fixes the sqlfluff violations that keep coming back in dbt models. Needs `dbt`.
- **notion-page-review** — reviews a Notion page tree and posts the comments you approve. Needs `notion`.

## Agents

The forked workers that skills run under, the lens worker `review-runner` fans out to, and the swarm's verifier and builder. Where they fit is shown in `docs/architecture.md`.

- **triage** — cheap read-only worker (Haiku) that summarises. It never posts.
- **review-runner** — Opus worker that runs `pr-review` steps 1–4 for one PR — the only place those steps and
  the bundle-vs-live-read contract are written.
- **review-lens** — read-only Opus worker (tools `Read`, `Grep`, `Glob`) that `review-runner` fans out to for `--deep`,
  one per lens over the bundle. It returns claims, never posts, and `review-runner` verifies each one.
- **delta-runner** — Sonnet worker for an attended `follow_up` re-review: reads `delta.patch` and `prior.json` only and
  cites a delta hunk per earlier finding; `fetch-context.sh --delta-check` judges its verdict. It never posts.
- **auto-runner** — Sonnet worker for the auto-approve path on trivial PRs.
- **verifier** — Opus worker, started fresh by the swarm's orchestrator, that checks a ticket's `READY` head, its merged
  commit and an epic's agent gates. It never wrote the change, and only it records a pass.
- **builder** — swarm worker that builds one assigned ticket in its own worktree, pushes and returns grammar lines. It
  never opens or merges a PR.
