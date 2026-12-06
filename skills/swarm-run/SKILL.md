---
name: swarm-run
description: "The swarm orchestrator's tick: assigns an approved epic's tickets, drains returns, integrates and verifies PRs, writes the digest. Use when running or resuming an epic's swarm, or on its tick wake-up. Not for one ticket (`ticket-pickup`) or a PR you own alone (`pr-watch`)."
metadata:
  version: "11"
  updated: "2026-12-06"
  reviewed: "2026-11-11"
user-invocable: true
argument-hint: "<epic key>"
---

# swarm-run — the orchestrator's tick

`$BATON/docs/swarm.md` is the contract: § The swarm tick fixes the order, § Authority matrix who decides. This skill
carries the steps out with the engine; it restates no rule. Every step reads disk, the tracker and git, never memory or
a quoted table. The orchestrator never builds a ticket, not even a hotfix. Scratch: `CTX=$(mktemp -d)`, spelled out in
each call. `E=$BATON/context-db/bin`. Commands per step: `reference/commands.md`; the tick as a picture: `reference/flow.md`.

## 0. Start the session

1. Register on the command line, never by an exported variable, which the target ignores:
   `make -C $BATON/context-db session-register NAME=<name> EPIC=<key> ROLE=orchestrator` (a successor adds
   `SUCCESSOR_OF=<predecessor>`). Without the role `swarm.py tick` reads no orchestrator (with the hard stop armed, an
   epic cap then closes the pool), and an epic `STOP` denies this session's own calls.
2. `python3 $E/swarm.py show <key>` must find the ledger. None → `swarm-run: no task ledger for <key> — decompose and
   get the owner's go first`, and stop.
3. A successor sends `ASSIGN <ticket> <file> rebrief=1` to every worker with an open assignment and a live run.
4. Headless (no `AskUserQuestion`): every owner question goes to the `Decisions` block (`docs/carousel.md` § No tool),
   which ends the reply and the digest; the rest of the tick is the same.

## 1. Read

`python3 $E/swarm.py tick <key> --json > $CTX/tick.json` (it also runs the budget sweep). Then the tracker (the epic,
its children, their PRs) and the branches. Ledger and branches disagree → `swarm.py resume <key> --repo-dir <clone>
--json`; decide, or ask, before `--apply`.

## 2. Inbox

Run `/swarm-inbox <key> <peer lines…>` (a forked sweep): after the key, only the peer lines the outbox does not hold: a returned run's whole final message goes through
`python3 $E/swarm_msg.py held --key <key> <worker> - <<'V'` … `V`, one answer per line (`reference/commands.md` § held:
drop `held`, pass the rest, a `conflict` is `swarm-inbox` § Steps, `other` is kept and read by you). It returns one `ITEM` line per new outbox and inbox
line, peer line, tracker comment, PR event, chat item where the machine has chat, and due watch; `NO-OP` means nothing
new. The sweep writes nothing: you act on each item (apply, ack) first, then run its trailers, `MARK`, `SEEN` and
`CLOSE-DRAFT`, never the other way round: a line read and not applied is not brought back by a resend. `MARK` moves each read mark to the count the sweep read, so a line that arrived while it read stays unread; never run
`swarm_msg.py drain` on those boxes at the tick, it marks to the length at that moment. A read-failed line is unknown,
never quiet. A `STOP` or `HOLD` acts first. Status lines go through `swarm.py apply <key> "<line>"`; ack each id (`swarm_msg.py ack --as <your lane>`). An item `ref=<id>!conflict` is not applied as it stands: `swarm-inbox` § Steps says what to do. `swarm_msg.py pending`:
re-send once with the same id; the next window makes the lane `unreachable` (step 5). Inside `swarm.reopen_minutes`
a miss is a wait, never a loss.

## 3. Decisions

`BLOCKED`: the `<who>` acts; yours → re-brief, reassign, park or ask. `NEEDS` → resolve the fact (`env-init`), then
re-brief. `DECISION` → `swarm.py decision <key> --question … --for-ticket <t>`. A comment that adds scope is a dated
delta on the epic and starts nothing before a go. Batch every open decision into one carousel, only while you hold no
lease and run no child; otherwise, and headless, into the `Decisions` block. The answer closes it with its line
(`--close <id> --line`). A question with no safe default parks only the work behind it.

## 4. Assign

Take only `assignable` from the tick; it is empty past `max_workers`, before `plan_approved`, under a `STOP`, or past
the epic cap with `swarm.budget.hard_stop` armed, and `no_assign` says why: assign nothing and put the reason in the digest. Never assign around it.

- **Probe a peer first:** `ListAgents`, by ref; where the harness has no peer list, the registry row's heartbeat.
- **Per ticket:** `ticket-pickup` for the sizing, the Done-when probe and the sketch (its launch step is replaced by
  this one); a worktree and branch from the default branch; `swarm.py assign --kind …` first, because `caps` prints
  the headless `flag:` line only once the row's kind is set; then `swarm_budget.py caps <key> <ticket>`; the assignment
  file from `$BATON/context-db/_templates/assignment.md` at `.context/state/swarm/<key>/<worker>/assignment.md`, every
  field filled; the `ASSIGN` line into the worker's inbox (`swarm_msg.py format` + `send --inbox`).
- **Spawn all in one message**, in the background, the model the Sizing line names, one worktree each. A headless
  worker takes the caps' `flag:` line (`--max-budget-usd`).
- **Record each ref right after the spawn:** the spawn is what makes a worker's ref (a subagent's agent id, a peer's or
  headless run's session id), so `assign` ran without one. For each spawned worker run
  `swarm.py progress <key> <ticket> --ref <ref>` before anything else; it moves no row, and without it the budget sweep
  prints `spend-unread` and the worker's row reads $0.
- **An incident lane** is only for breakage in what is merged: `swarm.py add <key> <t> --incident`, a dated re-plan
  delta on the epic, the owner approves after. It pre-empts the queue. You never take the fix yourself.

## 5. Stalls

Only `assigned` and `claimed` rows stall. Per `stalled` entry, by its `next`: `count` → `swarm.py progress <key> <t>
--stall`; `rebrief` → count it and send one `ASSIGN … rebrief=1` with what is missing in `note="…"` (one sentence, 300 characters at most);
`reassign-or-park` → a new worker (`swarm.py assign`) or `swarm.py status <key> <t> parked --reason "…"` plus the
`PARKED` line. Each leaves its ledger line. A lost worker (`unreachable`, `⚠ STALE`, ended with no return, lost its
background task) → `swarm.py resume <key> --repo-dir <clone> --json`. `resume` gives every assigned or claimed row an
`action` and reads no heartbeat, so apply one only to the ticket whose worker failed the liveness probe (step 4's
`ListAgents` by ref, or the reopen window first), never to a live worker's row: `none` is a no-op; `drive-to-merge` →
step 7; `respawn-in-place` → resume its run with the note and the findings in its assignment file; `reassign` → a new worker;
`record-merge` or `update` → `--apply`; `ask` → step 3. A live but stalled run gets the `rebrief` above, a gone run is
respawned, never messaged. **Before you touch a worktree**,
`ps -eo pid,args` for its path: a worker that ended its turn on a background CI is still running, a merge into its
worktree voids that run, and its CI line is a placeholder until the run ends.

## 6. Budget

A cap is a signal, a stop is a setting (`docs/swarm.md` § Authority matrix). Read the tick's `budget`, `signals` and
`no_assign`; `swarm_budget.py digest <key>` gives the digest's lines. Each `signal` line names its `action`:
`replace-worker` → that worker's next re-brief is a fresh spawn, ledger first: `swarm.py assign <key> <t> --rebrief
--kind … --name <fresh lane>`, then the spawn with a new assignment file, then its ref with `progress --ref` (a retired
ref is refused; a re-brief of a run past any cap is refused); `stopped` → the armed STOP stands, nothing spawns, the
owner's call; `hand-off` (your
own session) → finish the tick, tell the owner in the digest and `session-handoff`; `owner` (the epic cap) → the
digest asks the owner to raise the cap or end the epic. Neither closes the pool. With
`swarm.budget.hard_stop` armed a breach writes the STOP and prints `task-stop <ticket> task=<id>`: `TaskStop` that id;
never a pid, never a pattern. Only the owner raises a cap.

## 7. Integrate

For each `integrate` entry (a `READY` with no PR) or a peer's `PR` line, in this order (`reference/integrate.md`):

1. **Draft PR** from the worker's body file, as soon as its branch is on the remote (the hosted run starts only on a PR): `gh pr create -R <owner/repo> --draft --base <default> --head <worker
   branch> --title "<title>" --body-file <file> </dev/null`, the title passing `commit_style.py title`, then
   `swarm.py status <key> <t> pr --pr <n>`. It stays a draft until the review overview, the miss check and the
   verifier's `phase=read` are all back, because a repo's own auto-merge can merge a non-draft PR once its gates hold.
2. **Code owners at PR open:** owners per touched path from the live `CODEOWNERS` and the branch protection. A path
   whose only reachable owner is the author → `swarm.py decision <key> --question "needs owner of <path>: only the author
   can review it" --for-ticket <t>`, which the digest's Decisions block shows, before any `READY` head counts.
   Approved means `reviewDecision: APPROVED`, never one review.
3. **Protected paths:** `swarm.protected_paths` (default `.github/`, `hooks/`, `settings*.json`) plus every path the
   repo's own merge gate reserves for its owner (its auto-merge workflow or rulesets, read at the base). A PR on one is
   never merged by you: `swarm.py decision <key> --question "needs the owner's merge of PR <n>: <path>" --for-ticket <t>`,
   which the digest's Decisions block shows. Where the repo's auto-merge would still take it,
   stop at `NEEDS owner` before `gh pr ready`: marking it ready arms that merge.
4. **Review:** the `review-runner` overview (`model: sonnet` for a diff of 20 changed lines or fewer, by `git diff
   --shortstat`) and the miss check (`docs/miss-check.md`), yours at the first push and after each fix round (the builder writes `Miss check: pending the orchestrator's run`). Findings → the findings into the worker's assignment file under the store, then `ASSIGN <t> <file> rebrief=1` with one
   sentence in `note="…"` (300 characters at most) naming them, then resume that worker. A clean review needs no wake. After `swarm.fix_rounds`
   (default 2) re-briefs with findings, only a `BLOCK`, a failed check or a finding that loses or exposes data starts
   another; the rest is answered in the thread and listed as follow-ups in the close comment and the digest.
5. **Ready and watch:** with the overview, the miss check and step 8's `phase=read` back, no protected path and
   `ci_evidence.py check` passing at the head (`reference/integrate.md` § Hosted CI), `gh pr ready`, then arm
   `pr-watch`. Two open PRs of the epic on one file: ready the one nearer its merge first; the other merges the base
   before its read. When the only open gate is one known check run, wait with a background
   `gh run watch <id> --exit-status`, never a Monitor window. After a push, cancel the review runs on the old head.
6. **Merge gate**, read from `swarm.merge.<owner/repo>` (`auto | orchestrator | owner`, default `orchestrator`): when
   the gates hold at the `READY` head, `swarm.py status <key> <t> ready-to-merge --head <sha>`. `orchestrator` → one
   standalone `bash $BATON/skills/pr-watch/pr-merge.sh <owner/repo> <pr> <READY sha>` call; `auto` and `owner` →
   watch for it. A moved head, a base update included, needs a new `READY`; it keeps its `phase=read` pass only on
   two conditions, both: `ci_evidence.py merge-only` exits 0 against the read head AND `ci_evidence.py check` exits 0
   at the new head, carried first with `swarm.py progress … --carry-read`, which moves the READY head in force to the
   new head: the `ready-to-merge --head`, the `pr-merge.sh` sha and the verifier's `HEAD` then take it
   (`reference/integrate.md` § Hosted CI). Never an admin or bypass merge.
7. **Merged:** `swarm.py status <key> <t> merged --pr <n> --sha <sha> [--merged-by owner|auto]`, `MERGED` into the
   worker's inbox, and `DONE` for a background worker whose run has ended.

## 8. Verify

Read each verifier return on stdin, never as a shell argument (its notes carry backticks the shell would run):
`python3 $E/swarm_msg.py parse-verdict - <<'V'` … `V` (`reference/integrate.md` § The return, read): exit 0 is a
verdict; 3, 4 or 5 is no verdict (one re-run, then read the return yourself as a `NEEDS`); 6 is its `NEEDS`, resolve the fact first. Each `READY` head before its merge → a fresh `verifier`, `PHASE: read` (`reference/integrate.md` has the line): `FAIL` → a
re-brief; `PASS` opens step 7's gate for that head only, at the next tick. Each merged PR → a fresh `verifier`, `PHASE:
merged`; it alone calls `swarm.py pass`. A `FAIL` → `swarm.py status <key> <t> blocked --reason "…"`, and the fix is a new
assignment on a new branch. All passed → `ticket-close`, then `swarm.py status <key> <t> done`. Gate runs (`docs/swarm.md`
§ Lifecycle): the epic body to `$CTX/plan.md`; one per `### Steps` row that holds an open agent gate (first fill the *Merged first* cells with ticket
keys and post the body back; `GATES:` the row's open agent gates, `CHILDREN:` its tickets), with no `### Steps` one after
the last `phase=merged`; a gate due later is watched and run later. Each: `gates.py status`, a verifier `PHASE: gates`, the
signed file posted back; human gates to the owner (step 3) and `gates.py sign --by owner`. The epic closes only on exit 0.

**The close comment's operator block.** Before `ticket-close` posts on the epic, write the four lines of
`docs/operator-brief.md` for the epic as a whole, labelled `Can now:`, `Do differently:`, `Check with:` and `Not covered:`:
what the owner can now do, must do differently, checks with and still lacks. Draw them from the merged children's blocks (`python3 $BATON/skills/pr-open/operator_brief.py extract
--pr <owner/repo> <n>` per child), never from a worker's return. Save them under `## For the operator` in `$CTX/close.md`
and run `python3 $BATON/skills/pr-open/operator_brief.py check $CTX/close.md`: any warning is fixed before the post.
The comment carries that block as written; it is drawn from the children's PR-body blocks, so the PR body stays the
source (`docs/operator-brief.md`). A close comment without it is not posted.

## 9. Digest

The tick's `digest` line decides, never memory: `digest due (first|wave-end|window)` means post on this tick, `digest
not-due next=<iso>` means post nothing (`tick.json`'s `digest.due`). It is due before the first digest, at a wave end and once
`swarm.digest_hours` (default 4) have passed since the last and the ledger changed (`digest not-due unchanged` otherwise). Due →
`/swarm-status <key>` (`--wave-end` when the line says `wave-end`), which agrees with `digest.py due` and owns what the digest
holds and how it is posted. Post what it renders and never rewrite it. Headless, it ends with the `Decisions` block.

## 10. Flush

`swarm.py render <key>` into the context doc's `## Swarm` section (`ctx_str_replace`), `session-register`'s flush for
the heartbeat, and the next wake-up no later than the next due watch or digest. At a wave boundary, end the session
with `session-handoff` and its next-session prompt: one scope per session.
