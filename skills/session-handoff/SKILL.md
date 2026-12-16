---
name: session-handoff
description: "Flushes durable knowledge before a session ends or a ticket/PR/epic step lands: context doc, priorities, indexes, stats, the next-session prompt; then stops monitors, closes the registry row, ends with the close line. Invoke when finishing work, before ending a session, or on \"wrap up / hand off / update context\"."
metadata:
  version: "50"
  updated: "2026-12-15"
  reviewed: "2026-11-05"
user-invocable: true
---

# session-handoff — flush before you end

A compacted transcript has already lost the nuance; the knowledge only survives if it is written
to the durable docs. Run this close-out whenever a ticket/PR/epic step lands, or before ending a
session. It implements the **§ Cost & context hygiene "Flush at every step"** and **"Scope → flush →
end"** rules in `$BATON/WORKSPACE.md` (the shared body of the root `CLAUDE.md`).

## Checklist

1. **Context doc** — the initiative's local living doc in its domain folder (the `.context/` file,
   *not* the tracker epic; e.g. `.context/<domain>/<key>-<slug>.md` or `.context/<domain>/epics/<slug>.md`) — find it in
   `.context/INDEX.md` or with `make -C $BATON/context-db find DOMAIN=<domain>`:
   Every write below goes through the ctx tools (`WORKSPACE.md` § The `.context/` DB; a direct `Write`/`Edit`
   of a context doc is denied), keyed by the doc's path without `.md`:
   - Add a dated one-liner to the **Session log**: `ctx_log` with the doc key and the text (the epic type
     appends it — oldest first — and dates it).
   - Update the relevant fixed section (*What was built* — PRs per repo; *Key decisions & gotchas*;
     *Infra/secrets locations*; *Remaining work*) with anything durable you learned or shipped
     (`ctx_str_replace` of the exact old text, or `ctx_insert` after a line). Keep
     the doc lean — long history goes to `.context/archive/<slug>-log.md`.
   - **Architecture** — only when a PR on this initiative landed since the last flush and its diagram plan
     carries a WHERE block (`where=` in `diagram-plan.py --pr <owner/repo> <n> --check`'s marker, or in the
     merged PR body's own `<!-- diagram-plan: … -->` line; `docs/diagrams.md` § Zoom and gate per surface,
     Handoff row): update the doc's optional `## Architecture` section with that WHERE, rendered as the plain
     nested list (`docs/diagrams.md` § Rendering), through `ctx_str_replace`/`ctx_insert`. When the map does
     not move, add one Session log line instead: `Architecture unchanged: <reason>`. A landed PR with no
     `where=` needs nothing here.
   - **Plain words** — only when the doc has an optional `## In plain words` section. Keep it current the way
     `## Architecture` is kept: when a PR on this initiative landed since the last flush and makes a line
     there untrue, drop that line (`ctx_str_replace`) and log `Plain words: dropped <n> line(s) (#<pr>)`; keep the
     section at ≤10 lines. When nothing moved, add one Session log line instead: `Plain words unchanged:
     <reason>`. Never add or reword a line: only the operator confirms one, in a `walkthrough`. A doc
     without the section needs nothing here.
   - **Cap the Session log.** Run `ctx_maintain` on the doc's store (Bash fallback: `ctx_adapter.py ctx
     maintain`) — a no-op below the store's size guard (30KB); past it, it keeps the newest ~6 entries
     (`maintain.keep_log` in `ctx-store.json`) in the doc, oldest-first, and moves the rest verbatim into the
     archive doc `.context/archive/<slug>-log.md`, newest-first (the `log` type's order) — no manual
     move-and-reverse. A missing archive doc is created by `maintain` itself, valid for the `log` type.
     `make -C $BATON/context-db verify` warns at the same **30 KB** (64 KB for `type: reference`/`repo`) — an oversized doc thrashes any session
     that re-reads it after a compact, so run `maintain` (or split the doc) as soon as you see the warning.
   - Reference every ticket/PR as a clickable link (§ Rules).
2. **Priorities** — where `.context/reference/priorities.md` exists, tick the matching checkbox(es)
   (`ctx_str_replace`) and add the next step if one emerged (`ctx_insert`) (an environment without that
   file skips this step).
3. **Task-specific docs** — if you did a PR review, update `.context/pr-reviews/<repo>.md`
   and its README; if on-call, append `.context/on-call/rotations/<week>.md`; if you're the
   self-assessment session, append `.context/self-assessment/weeks/<week>.md` — through the ctx
   tools as in step 1. New docs are created with `make -C $BATON/context-db new TYPE=… DOMAIN=… SLUG=…`.
4. **Memory** — only if a *situational* fact worth recalling emerged (not an always-on rule — those
   go to `WORKSPACE.md` § Rules). Write or update the note **and** add or fix its one-line entry in
   `MEMORY.md`: `- [Title](<note>.md) — <hook>`, the whole line ≤ 150 characters (`MEMORY_LINE_WARN`) —
   the hook says when the note applies, never what it says. Prefer updating an existing note over adding
   a duplicate; delete notes proven wrong. Then `python3 $BATON/skills/memory-prune/memory_check.py` must
   exit 0 (no `LONG_LINE`, `INDEX_BUDGET` or `SECRET`); a `LONG_LINE` or `INDEX_BUDGET` is fixed now, by
   shortening the line or running `memory-prune` — never left for the next kit-health run.
5. **Index integrity and context sync** — nothing to run: after every `.context/` write the kit's hooks validate
   the doc, regenerate `INDEX.md` and `SESSION_INDEX.md`, touch your registry row and — when `.context/` is its
   own git repository with a remote (`context.sync`, `docs/context-sync.md`) — commit and push it. A
   `ctx validate: …` system message after a write is a finding — fix it now. A `context sync: conflict pending …`
   message names a doc a person must resolve: do it (or hand it over in the prompt below), then
   `make -C $BATON/context-db context-sync` must say `pushed` or `clean`; `session-end` in step 9 prints the
   same line — a session must not end with `push pending` unmentioned. If you added a
   skill, its trigger goes in its description (an ordering hint in `WORKSPACE.md` § Skills only when one applies). If you added a memory note, confirm it has a
   `MEMORY.md` line (no orphans). Every `[[wikilink]]` should resolve.
6. **Signing** — only where the env config has `systems.signed_commits: true`: pending commits go through
   the `sign-queue` skill (enqueue; the user drains). Don't leave a session with unpushed signed work
   unmentioned. Elsewhere, commits are pushed directly per the repo's own conventions.
7. **Stop your monitors** — `TaskStop` every `pr-watch` / other `Monitor` this session armed *before*
   the registry step, so no event fires into a session that is ending (and the successor re-arms from a
   clean list, one watcher per PR across sessions). A session whose PRs all wait on host/human gates
   should *arrive* here after two idle Monitor windows rather than re-arming a third — an idle watcher
   costs a full-prefix wake-up per expiry, a parked session costs nothing (`pr-watch`
   § Park when the gates are not yours).
8. **What the session did, then its stats.** First run `make -C $BATON/context-db session-activity` (zero
   model turns; the transcript's files edited, commits, PRs, tickets, drafts and compactions, identifiers only)
   and treat the list as a checklist: every item is reflected in the context doc above or named here as
   deliberately left out; no transcript → one line saying so, then flush from memory as before. The same
   block lands under `## What this session did` at `session-end`. Then the stats:
   run `make -C $BATON/context-db session-stats` — it prints **the
   block** (window, prompts, token split, spend basis, top tools, delegation, PR + ticket lists,
   hand-offs; zero model turns, derived from the transcript via `$CLAUDE_CODE_SESSION_ID`), which lands
   for you under `## Session stats` in `.context/sessions/<name>.md`, together with one row in
   `.context/sessions/_ledger.md`, when `session-end` runs (step 9) — don't paste it twice. Then put:
   - the **one-liner** — already on your registry row's `stats:` field (turns · hours · ctx peak/avg ·
     cache-read · out · ~$ · compactions · tool calls · PRs · tickets · sign jobs · drafts; kept current
     by every register/touch/end, no extra command needed) — into the context doc's wind-down
     **Session log** entry;
   - one line of *judgment* next to the numbers in the context doc (what drove the cost: fat
     prefix × watcher events, a CI-log read at full prefix, etc.) — the numbers alone don't teach the
     next session anything.
   Turns are deduped API requests; spend is a per-model list-price estimate and the
   TOTAL of main session + every subagent transcript (`<session-id>/subagents/*.jsonl`) — quote the total,
   the block shows the main/subagent split — and say "estimate" when you quote it. If the transcript isn't discoverable (no
   `CLAUDE_CODE_SESSION_ID`, e.g. a subagent), say so and skip; never invent the figures.
9. **Session registry + PR watches** — first refresh `.context/sessions/<name>/prs.tsv` in place of the prose `## Open PRs`
   (every open PR you own: `repo`, `pr`, `head7`, `state` — read from `gh pr view <n> --json state`, never typed from memory — `ticket`; an orchestrator also leaves the swarm ledger current; a refresh keeps the review-claim rows of `CLAIM=`):
   your `pr-watch` `Monitor`s died with step 7, and the successor's `session-register` startup step
   re-arms exactly that list. Then mark the session ended:
   `make -C $BATON/context-db session-end NAME=<name> NEXT=<prompt file>` (step 10 writes the file; or
   `session-touch` if you're only pausing). The registry row carries **~$ est.** — the same TOTAL
   (main + subagents) quoted in step 8, list-price — and the prompt as their own columns.
   Keeps `.context/SESSION_INDEX.md` honest about who is still live, and `session-end` is what writes
   the stats block + ledger row of step 8. (Setup: the `session-register` skill.) After `session-end` (here or in
   step 10), run `make -C $BATON/context-db mission-build` so the private mission-control page shows the ended
   row: a local file, zero model turns, never a publish.
   Then free the review snapshots: `python3 $BATON/context-db/bin/kit_profile.py scratch --sweep-pr-review` removes only this
   session's own `pr-review/` scratch (`next.md` and `session-name` stay).
10. **Next-session prompt — only when there is one to write (a closing session
    with nothing to hand over does not force one).** Decide first: does *this* session own follow-on work
    — an open PR, a ticket still in progress, or an agreed next step on its own epic? Work that belongs to
    another session, or that simply finished clean, does not count.
    When it is genuinely unclear whether this session owns the follow-on work, ask it as an
    `AskUserQuestion` carousel rather than deciding silently (`docs/carousel.md`).
    - **Nothing to hand over:** run `session-end` (or `session-touch`) with no `NEXT`, and say so plainly
      in your final message — "no follow-up from this session". If a stale prompt from earlier in the
      session is still on file and no longer true, withdraw it with `NEXT=none` rather than leaving it to
      mislead the successor. A pointer to another session's open PR/ticket goes in the context doc as a
      note (step 1), never into the prompt. If the lane itself is done — folded into another session,
      abandoned — and it is worth a one-line marker for a reader of the raw file, `NEXT` may hold a "No
      successor: …" note instead of being omitted; either way it is not a real prompt, so the Ended table
      never lists the session for it (`gen_sessions.py`'s `has_next_prompt`).
    - **Something to hand over:** draft the prompt a fresh session on this lane should be started with.
      It opens with `### Since last handoff` — decisions taken (one pointer to the ledger lines, not a second copy), PRs landed, open assumptions (the session file's `## Assumptions` list, when
      present), and what moved in the epic doc's `## Architecture` section (when the doc has one) — built
      from the activity list (`make session-activity`, step 8) and the ledger lines, no extra turn. A session with no predecessor handoff to diff against writes `first handoff` instead
      of the block. Directly under it, write `### What changed, in plain words`: **one line per PR landed since the last
      handoff** — its link, and its `Do differently:` line (from `python3 $BATON/skills/pr-open/operator_brief.py extract --pr <o>/<r> <n>`,
      copied unchanged — `docs/operator-brief.md`) only when that line is not `Nothing.`; exit 1 (no block) gets `no operator block` after its link,
      exit 2 (the read failed) is reported, never written as no block; no PR landed means no section. Count a PR as landed only
      when `gh pr view <n> --json state` says `MERGED`: the `make session-activity` PR line (`merged`, `merge failed`, `merge unconfirmed`) is a hint, and
      that state decides. The whole prompt is **25 lines at most**
      (`length_check.py --surface handoff` counts them): the block above, then
      plain lines (no code fence inside), covering the session `NAME` to register (successor of `<this
      name>`, as `SUCCESSOR_OF=<this name>`), the epic and tickets *this session* owned, the files to read first (context doc sections,
      exports), what it owns and must NOT touch, the first task with its ticket, open follow-ups (drafts by
      `draft_id`, pending verdicts), the open user actions as the table `python3 $BATON/context-db/bin/user_asks.py list --session <name>` prints (close a done or moot one first: `close <id> --reason <why>`; the successor's register copies the rows), this session's ledger lines — the *Key decisions & gotchas* lines dated
      today, or since the last handoff (`docs/carousel.md`), and the open PRs / watchers to
      re-arm (or "none"). The ledger lines are **a count and a pointer**: "N decision lines dated since the last handoff —
      see the context doc's *Key decisions & gotchas* section", never a paraphrase and not copied into the prompt. Before `session-end`, run the
      cold-reader gate on the drafted prompt (`docs/cold-reader.md`) and fix it on a miss before handing
      it off. Also, before this step's prompt is written, fork the miss check (`docs/miss-check.md`) on the draft, the
      `## Done when` of each ticket the session worked (read from the tracker; `none` when none has one) and the session's `git diff --stat`: its result line goes under `### Since last handoff`,
      each unfixed `MISSED` becomes a bullet there and an item in the same turn's carousel, the run is logged through `ctx_log` (`section: Log`; `--section Log` on the Bash route). Run `python3
      $BATON/context-db/bin/kit_profile.py scratch` once and use the **printed path** (a per-session dir
      that exists on every machine — never a bare `/tmp` path, which sessions overwrite; shell variables do
      not survive between tool calls, so the Write call takes the literal path) to write the prompt to
      `<dir>/next.md`; right after that write, run `python3 $BATON/context-db/bin/length_check.py
      <dir>/next.md --surface handoff` — it counts words (600) and lines (25) and prints one `LENGTH:` line; fold it into this step's close-out, never a reason
      to withhold the handoff; trim or point at the context doc instead when it's over. Then pass the same
      path to the registry step: `make -C $BATON/context-db session-end NAME=<name>
      NEXT=<dir>/next.md` (`session-touch … NEXT=<dir>/next.md` when only pausing). It lands in `## Next
      session` of your session file — never copied into `SESSION_INDEX.md` itself, which shows only a
      starter that points at that file and section (a paste-ready "Register as the successor of `<name>`;
      your prompt is in `<path>` § Next session." plus a link) — the successor's `session-register` startup
      opens the file from there and reads the full text. Then the final message
      carries the same prompt in a code block, so the user can paste it into the new session without opening the
      index. Internal surface: local paths are fine here. (The order of the final message is fixed in step 12.)
11. **Coordination** — if another active session owns follow-on work (check `SESSION_INDEX.md`),
   leave the handoff in the context doc; message a peer only for a lock/handoff, not to dump
   context (`$BATON/WORKSPACE.md` § Cost & context hygiene).
12. **The final message — one order.** Nothing before the carousel call is the end of the turn; the message that ends it has
    this order and no other: **(1)** the step-10 prompt in its code block (or "no follow-up from this session"), **(2)** the
    close line of step 13. No offer, question or "tell me if" in prose, in the message or before it. Every offer for the
    turn goes into **one carousel** (`docs/carousel.md`), called before the final message: `/session-retro` ("Run a retro of
    this session against the kit?", skipped for a short read-only session), `session-retro`'s own offers (`/memory-prune`
    after memory notes, `/kit-health lint` after three docs touched) and any other open decision. A yes to the retro runs it
    now, before the session ends; it forks, so the main session pays only for its ≤ 15-line result. **Headless**
    (no `AskUserQuestion`): the same offers become the numbered `Decisions` block (`docs/carousel.md` § No tool), the last
    thing in the reply, after the prompt block and the close line.
13. **Close the process — the close line, last in an interactive final message.** Once step 9's `session-end` has run, say the
    session is finished and that this claude process/pane should close now (`/exit`, or close the pane). A
    handed-off session that keeps running is a zombie: its row says `ended`, but the live process pins the
    transcript's mtime (a "move transcripts idle > N days" cleanup matches nothing and a dedicated transcript
    volume fills) and its heartbeat keeps touching a row nobody works on. The ones already left behind:
    `bash $BATON/skills/session-register/zombie-sweep.sh` lists them, `--kill` ends them
    (`skills/session-register/reference/lifecycle.md` § Zombie sweep); `kit-health` § 4 warns while one runs. A pane left
    open is ended by a zombie sweep (the heartbeat's daily run, or one run by hand; SIGTERM, exit code 143) with a notice in the pane; no work is lost.

## Done when

The next session could pick up cold from `.context/` alone — no reliance on this transcript. Either its
start prompt is in the registry **and** in your final chat message (step 10, order in step 12), or there genuinely is no
follow-on work and your final message says so instead of inventing one.
Then end the session — the process closes (step 13), it does not idle on (don't let it sprawl past its ticket; the backstop is a clone install's own
`settings.json`, or on a plugin install the user's `autoCompactWindow` setting in `~/.claude/settings.json`
(`/autocompact 200k`), or `CLAUDE_CODE_AUTO_COMPACT_WINDOW` for cloud — not a reason to keep a session alive).
