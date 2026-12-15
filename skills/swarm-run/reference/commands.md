# commands.md — the engine calls per step

`E=$BATON/context-db/bin`. Each script's own docstring is the full usage; this is the subset a tick runs. `<lane>` is
the orchestrator's registered name, the `from=` on its lines.

| Step | Call |
|---|---|
| 0 | `make -C $BATON/context-db session-register NAME=<lane> EPIC=<key> ROLE=orchestrator [SUCCESSOR_OF=<old>]` |
| 1 | `python3 $E/swarm.py tick <key> --json` · `python3 $E/swarm.py resume <key> --repo-dir <clone> --json` |
| 2 | `/swarm-inbox <key> <peer lines…>`, then its trailers: `python3 $BATON/skills/swarm-inbox/scripts/inbox.py mark <key> <lane>/<in\|out>=<n>…` · `… inbox.py seen <key> --at <iso> --refs <ids>` · `… inbox.py draft-close --key <key> <id> --outcome sent\|sent-edited\|gone` · `python3 $E/swarm.py apply <key> "<line>"` · `python3 $E/swarm_msg.py ack --key <key> --as <lane> <id>…` · `python3 $E/swarm_msg.py pending --key <key>` |
| 3 | `python3 $E/swarm.py decision <key> --question "…" --for-ticket <t>` · `… decision <key> --close <id> --line "<decision line>"` |
| 4 | `python3 $E/swarm.py assign <key> <t> --kind subagent\|peer\|headless --name <worker> --ref <ref> --worktree <dir> --branch <b>`, then `python3 $E/swarm_budget.py caps <key> <t>` (the `flag:` line needs the kind set) · `python3 $E/swarm_msg.py format ASSIGN <t> <file> --from <lane> --key <key>` · `python3 $E/swarm_msg.py send --key <key> <worker> "<line>" --inbox` |
| 4, incident | `python3 $E/swarm.py add <key> <t> --incident --area <path> --dw DW-<n>` |
| 5 | `python3 $E/swarm.py progress <key> <t> --stall` · `… assign <key> <t> --rebrief` with `format ASSIGN … --rebrief 1 --note "…"` · `… status <key> <t> parked --reason "…"` with `format PARKED <t> --from <lane> --reason "…"` |
| 6 | `python3 $E/swarm_budget.py status <key>` · `python3 $E/swarm_budget.py digest <key>` · a `replace-worker` signal: `python3 $E/swarm.py assign <key> <t> --rebrief --kind <kind> --name <fresh lane> --worktree <dir>`, the spawn, then `python3 $E/swarm.py progress <key> <t> --ref <the new spawn's ref>` |
| 7 | `python3 $E/kit_profile.py get swarm` (the `merge` map and `protected_paths`; exit 1 = every default) · `gh pr create -R <owner/repo> --draft --base <default> --head <worker branch> --title "<title>" --body-file <file> </dev/null` (the title passes `python3 $E/commit_style.py title`) · `python3 $E/swarm.py status <key> <t> pr --pr <n>` · `… status <key> <t> ready-to-merge --head <sha>` · `gh run watch <id> --exit-status` (background) · `bash $BATON/skills/pr-watch/pr-merge.sh <owner/repo> <pr> <sha>` · `… status <key> <t> merged --pr <n> --sha <sha>` |
| 8 | `python3 $E/gates.py status <plan>` · `python3 $E/gates.py sign <plan> VG-<n> --by owner --decision "<line>"` · `… status <key> <t> blocked --reason "…"` · `… status <key> <t> done` |
| 10 | `python3 $E/swarm.py render <key>` |

**held** (step 2): `swarm_msg.py held --key <key> <worker> - <<'V'` takes a returned run's whole final message on stdin and prints one answer per non-empty line; the exit is the highest per-line code, 2 only for bad usage.

| Answer | Exit | The session |
|---|---|---|
| `held` | 0 | drops the line: the outbox holds it (a bare `NEEDS`, `DECISION` or `Assumed:` line by its text) |
| `absent` | 1 | passes the line to the sweep, as a status or text line |
| `conflict` | 3 | passes it and treats it as `swarm-inbox` § Steps says: the id is held by another line |
| `other` | 4 | kept, not a grammar line (free text, a decline): reads it itself, never an error |
| `empty: nothing to do` | 0 | nothing |

A fix request carries its findings in the worker's assignment file under the store (a path that outlives a restart, never a scratch file); the line holds one sentence in `note`, `reason` and `ran` hold 300 characters at most (`format` and `send` refuse more). The verifier's return line is read with `swarm_msg.py parse-verdict` on stdin, `parse-verdict - <<'V'`, never as an argument (exit 3 empty, 4 a second line, 5 not the grammar, 6 the verifier's `NEEDS`).
`swarm.py assign` refuses past the caps, before the plan's go, under a `STOP` or `HOLD` and with a dependency not done;
a refusal is the answer, never a reason to retry around it.
