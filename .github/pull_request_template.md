<!--
Title = the squash commit on main. Conventional Commits (docs/commit-style.md), lower-case subject,
no trailing period, ≤ 72 characters:

  feat(pr-open): derive the diagram set from the diff
  fix(sync): release the mkdir lock on hosts without flock
  docs(kit): new-environment migration steps
  ci(kit): add the pr-issue check

Types: the list in docs/commit-style.md
-->

Closes #
<!-- Every PR comes from an issue. "Closes #N" = this PR finishes it (GitHub closes it on merge).
     "Refs #N" = one step of a larger issue, which stays open. No issue yet? Create it first.
     The pr-issue check fails without one. -->

## Overview

<!-- What this PR does and why, with the issue link. `skills/pr-open/SKILL.md` step 1 is the body's shape. -->

## Changes

## Diagrams

<!-- The set `python3 skills/pr-open/diagram-plan.py` derives from the diff. -->

## For the operator

<!-- Four lines, 20 words or fewer each (docs/operator-brief.md):
     Can now: · Do differently: · Check with: · Not covered:   (`Nothing.` when nothing applies) -->

## Verified

<!-- One line per check: `cmd` → `output` at the pushed head, `DW-<n> · <evidence>` for a ticket's Done-when ids.
     A bare claim ("tests pass") is refused; `Not verified locally: <reason>` when nothing ran. -->

## One honest limit

<!-- At most 3 lines: what this PR does not prove or cover. Also carries the open `Assumed: … (revisit: pr-open)` lines
     and the `Miss check: …` result line (docs/miss-check.md). -->

## Units touched

<!-- Each skill/agent whose behaviour changes: `name vN → vN+1`. Wording-only edits bump nothing: say so.
     The version bump itself follows docs/contributing.md § Releases. -->

## Machines

<!-- What a machine must do after `make claude_sync` — usually "nothing". A step every machine must take (a `kb.py migrate`,
     a `config-set`, a re-run of setup) also ends this body as a `BREAKING CHANGE: <step>` footer, after a blank line —
     below § One honest limit, only the diagram-plan marker and the session line may follow it: the squash commit carries
     that footer block and nothing else of the body, and the release notes and the bump level come from it
     (docs/contributing.md § Releases; the pr-title check). -->

<!-- Before you open the PR (not part of the body):
- `make -C context-db ci` green locally (every gate CI runs; `ALLOW_SKIP=1` for a missing tool)
- one type label (`enhancement`/`bug`/`documentation`) and one `area:*` label applied; `wording` too, if wording-only
- evals touched (`evals/<skill>-<case>/`) when a skill's `description:` or trigger wording changed
- no environment-specific value (ids, orgs, channels, hosts, token prefixes) added to a core file
- capabilities affected (every machine, or the `systems.*` flags involved) named, and § Machines filled
- `/kit-health` run on at least one machine after the change
-->
