---
name: kit-health
description: "Audits the kit on this machine: frontmatter versioning, env-value leaks, env-store coverage, wiring, an engine smoke. Run after `make claude_sync`, monthly, when a skill misbehaves, or to lint the store."
metadata:
  version: "93"
  updated: "2026-12-16"
  reviewed: "2026-11-04"
  facts: "aws.profile kit-health"
user-invocable: true
---

# kit-health — one run per environment, green everywhere

A run proves the kit is sound (frontmatter, no environment value in a kit file, the engine loads) and that
**this** machine is wired to its env store; each machine stamps `.context/kit-health/HEALTH-<env>.md`.
`/kit-health lint` is a different run: it checks what the store says, not the kit (§ Mode: lint, below).

1. **Run.** `SCRATCH=$(python3 $BATON/context-db/bin/kit_profile.py scratch); echo "report: $SCRATCH/kit-health.md"`
   then `python3 $BATON/skills/kit-health/kit-health.py --stale 90 --quiet --report "$SCRATCH/kit-health.md"`
   and Read the echoed path (shell variables do not survive between tool calls). Exit 0 GREEN · 1 AMBER ·
   2 RED. Read-only: only `--stamp` writes (and the separate `--sweep-scratch` Fix below). Sections 1–6 (kit, leaks, config, machine, engine, stamp); § 1 names
   the install mode (warns when it differs from the one setup.sh recorded) and
   warns when a newer kit release is out and names the update command; on a clone, § 1 also names the release
   channel, the installed tag and a held preview, and warns when the last sync applied an update it could not
   verify; on a plugin install, it checks the cache against the installed release's attested manifest and, when
   an update is pending, lists the files it would change; § 4 carries the `.context/` git-sync line
   (`context-sync-status`: warns when a git store syncs nothing or commits wait for a push, RED on a pending
   conflict — `docs/context-sync.md`); on a plugin install, lists the repo skills linked at the workspace root
   (`skills.link_repos`), RED on one that should not be there, and the repos with skills that are not named: tell the user, with the command the row gives; § 5 says whether `.context/` is an
   adopted ctx store (not adopted: `ctx_adapter.py adopt`, once; behind the kit's settings/types: the same
   `adopt` brings it forward); § 6 lists the units changed since the
   last stamp. A stale row in § 3: `/env-init --refresh`, never a hand-dated row.
2. **Judgement pass** — only when § 6 lists changed units or a unit is flagged: fork `triage` (the bare name first;
   `"ai-baton:triage"` only when the Agent tool lists no bare `triage`) with
   *"For each of these SKILL.md/agent files answer in one line, `<unit> · OK | <finding>`: is the
   `description` still what the body does?"* Everything else is machine-checked.
3. **MCP systems**: one cheap read call per enabled MCP-backed `systems.*`; a missing tool is one WARN
   `<system>: enabled but not connected here`. Never a write.
4. **Walk the findings** — one `AskUserQuestion` per finding (batch trivial ones; shape: `docs/carousel.md`): **Fix** (do it, re-run), **Ticket** (`ticket-open`, title `[KIT] …`, unassigned), **Accept** (leaks only: add the
   anchored `path:value` regex to `skills/kit-health/allow.txt` with a `# reason`; a stale unit is accepted
   by bumping `metadata.reviewed` after re-reading it). A leak's Fix: `kb.py set …`, then the skill
   reads it back. § 4's "ended session(s) left … of scratch" warning: Fix is
   `python3 $BATON/skills/kit-health/kit-health.py --sweep-scratch` (removes only the listed ended sessions' scratch dirs, plus the `pr-review/` bundles of other sessions: a gone `pid-<n>` owner, or no live recorded claude pid, no live registry row in the store the dir recorded and no file modified for 24 hours; a live pid, a live row or anything unreadable keeps the bundle, and a dir with no record falls to the 24-hour rule alone);
   § 4's "ended session(s) still run a claude process" warning: Fix is
   `bash $BATON/skills/session-register/zombie-sweep.sh --kill` (SIGTERM to the listed owners only; their heartbeats end the rows);
   § 4's `agents:` rows (a rendered workspace-level agent file missing, stale or lacking an env-store id): Fix is
   `python3 $BATON/context-db/bin/kit_profile.py render-agents --root <workspace root>`;
   § 4's "auto-memory over budget": Fix is `/memory-prune` (its own carousel, archive first). A Fix that touches a skill leaves `metadata.version` and `metadata.updated` to the release (`docs/contributing.md` § Versioning). **Every edit to a kit
   file** (an Accept, a Fix) is made in a worktree of a kit **checkout** off `origin/main`, never under `$BATON`
   on a plugin install: that is Claude Code's plugin cache, and `claude plugin update` overwrites it (§ 1 warns
   about a file changed there). No checkout yet: `gh repo clone <kit repo>` (§ 1 names it) into the workspace. A § 5 size finding on a doc a live session owns goes to that session (Ticket), never trimmed by the health run.
5. **Report.** One log per day and environment: `make -C $BATON/context-db new TYPE=log DOMAIN=kit-health
   SLUG=<YYYY-MM-DD>-<env> TITLE="kit-health <date> · <env>"` (the date of the report header), then add the report
   and each finding's outcome with `ctx_insert` (doc key `kit-health/<YYYY-MM-DD>-<env>`, after the title line) —
   a direct `Write`/`Edit` of a `.context/` doc is denied. When that log already exists (an earlier run today, or
   the re-run after a Fix), `new` refuses to clobber it: `ctx_insert` a `## Run <HH:MM>` section with the same
   content at the top of its body instead (a report's runs read newest first).
   Then `python3 $BATON/skills/kit-health/kit-health.py --archive-logs [--keep-logs N]` archives this environment's older
   logs through `ctx fm`, keeping the N newest (default 1), today's and the HEALTH doc; only `status: active`
   logs are touched, a `reference` one stays (idempotent; safe on a re-run).
6. **Stamp.** Re-run step 1 with `--stamp`: it refuses on any error **or un-accepted leak hit**, else
   writes the HEALTH doc (`last_green`, `kit_commit`, `kit_version`, `install_mode`, `warnings`) and re-indexes.
7. **PR.** Kit files the walk touched go out as one PR from that worktree (`pr-open`); after the merge (and
   `claude plugin update` on a plugin install), a run on each machine stamps it. Tell the user the verdict.

The script carries no environment's values: generic shapes plus this machine's configured values
(redacted). Optional fact `aws.profile kit-health`: the `aws_sso` probe's profile.

## Mode: lint (`/kit-health lint`)

Does the store still say what is true? Contract, claim rules and the fork brief: `docs/knowledge-lint.md`. Not part of
a health run: it stamps nothing in HEALTH and changes no kit file.

1. **Mechanical.** `python3 $BATON/context-db/bin/ctx_lint.py check` (add `--offline` when `gh` is unavailable or
   unwanted). One line per finding (`ORPHAN`, `DEAD`, `STALE`, `AGED`, `UNCHECKED`) or `CLEAN`; read-only.
   Config enums too: `python3 $BATON/skills/kit-health/kit-health.py --lint-config` checks the pr-review config's
   `auto_approve.mode`, `auto_comment.mode`, `auto_comment.approve_on_clean` (a string, or an object whose `.mode`
   counts), `auto_comment.on_stop` (null or false read as off, as the script does) and `walk.auto_dive` (none, warn or all), plus `auto_comment.approve_pending_hours` (a positive number); each bad value is one line, exit 2; no pr-review config at all: a "no config" line, exit 0 (the full run reports it as an error).
2. **Plan.** `ctx_lint.py plan` lists `FORK <domain> <model> <bytes>` lines (changed since the lint stamp, haiku, sonnet
   past 60 KB, at most 6) and `NOT READ <domain>` for the rest. Per `FORK` line, call `Agent` with that model and the
   brief in `docs/knowledge-lint.md`, the input being `ctx_lint.py bundle <domain>`; the forks run in parallel and use
   no tool.
3. **Verify.** Check each fork `STALE`/`CONTRADICTS` line against its system of record and drop what the record
   contradicts. `UNCHECKED` and `NOT READ` lines are reported, not asked.
4. **Walk** every remaining finding in **one** carousel (`docs/carousel.md`): **Fix**, **Ticket**, **Skip**, each
   option stating its consequence. Apply nothing before the answers are in.
5. **Apply** only the accepted fixes, through the ctx tools (`ctx_str_replace`, `ctx_fm`, `ctx_move`), never a direct
   write of a `.context/` doc; each fix adds one `Session log` line to its doc naming the finding. Then write the
   stamp `kit-health/lint-<env>` (`last_lint`, `not_read`) with `ctx_fm`, creating it with `make -C $BATON/context-db
   new TYPE=log DOMAIN=kit-health SLUG=lint-<env>` the first time.
