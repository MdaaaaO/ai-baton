# Architecture — one picture

How a session reaches the kit, the engine and the context DB, and what writes back. Solid arrows are loads and
calls; dotted arrows are writes. Which of these load into every session and which only on demand is
`docs/loading.md`; the directory listing is `docs/layout.md`.

```mermaid
flowchart TB
  S["Claude Code session"]
  C["root CLAUDE.md — the user's preamble"]
  W["WORKSPACE.md — shared body, always on"]
  E["environment.md — this machine's prose, always on"]
  SK["skills/*/SKILL.md — names + descriptions always on, body on invoke"]
  AG["agents/*.md — forked workers: context: fork, agent:, omitClaudeMd"]
  EN["engine: context-db/bin — kb.py · kit_profile.py · session.py · gen_index.py · verify.py · kit_verify.py · review_gate.py"]

  S --> C
  C -->|"@.claude/WORKSPACE.md (clone)"| W
  C -->|"@.context/reference/environment.md"| E
  S --> SK
  SK -->|"context: fork"| AG
  SK -->|"python3 $BATON/context-db/bin/… · make -C $BATON/context-db …"| EN
  AG --> EN

  subgraph DB[".context/ — the context DB, local to the machine, never synced"]
    D1["docs: INDEX.md + leaf docs (epic, reference, repo, meeting, …)"]
    D2["env store: reference/env/ — config.json + one table per system"]
    D3["session registry: sessions/*.md → SESSION_INDEX.md"]
    D4["state/ (pr-review ledger) · memory/ (auto-memory) · kit-health/ (stamp)"]
  end
  EN <--> D1
  EN <--> D2
  EN <--> D3
  EN <--> D4
  E -.->|"seeded once by setup.sh"| D2

  subgraph HK["hooks"]
    H1["settings.json SessionEnd → sync.sh (clone)"]
    H2["hooks/hooks.json SessionStart → kit_profile.py session-env + workspace-rules (plugin)"]
    H3["git hooks: pre-push (main guard) · commit-msg (commit style)"]
    H4["PreToolUse deny + PostToolUse + SessionStart → ctx_adapter.py → ctx verbs (both paths; silent until the store is adopted)"]
    MC["ctx MCP server (plugin.json / the workspace .mcp.json) → ctx_adapter.py mcp → ctx mcp"]
    H5["settings.json SessionStart → kit_profile.py session-env (clone)"]
  end
  H1 --> SY["sync.sh — fast-forward the kit, install the git hooks"]
  SY -.->|".sync-status, read by sync-check.sh at session-register"| EN
  SY -.-> K["$BATON — the kit: .claude/ on main (clone) or the plugin cache (plugin)"]
  H2 -.->|"WORKSPACE_* · CLAUDE_PROJECT_DIR · BATON for every Bash"| EN
  H2 -->|"workspace-rules: WORKSPACE.md on stdout (plugin)"| W
  PU["claude plugin update — the next release into the plugin cache"] -.-> K
  H3 --> K
  H4 -.->|"validate --changed --adopt · touch · brief · catalog refresh"| EN
  MC -->|"every model write to a .context/ doc"| D1
  H5 -.->|"CLAUDE_PROJECT_DIR · BATON for every Bash"| EN
```

## Reading the picture

- **Session → root `CLAUDE.md` / SessionStart hook**: the root `CLAUDE.md` is the one file the user owns; it imports
  the environment's prose (`.context/reference/environment.md`, seeded by `setup.sh` from
  `environment-template/environment.md`). The shared body (`WORKSPACE.md`, from the kit) arrives by import or hook:
  on a clone the same file imports `@.claude/WORKSPACE.md`; on a plugin install there is no `.claude/WORKSPACE.md`,
  so the SessionStart hook prints it (`kit_profile.py workspace-rules`) and Claude Code adds that output to the
  session's context (`docs/packaging.md` § Installing). Together with every unit's description this is the
  always-on layer.
- **Skills and agents**: Claude Code discovers `skills/*/SKILL.md` and `agents/*.md` (clone path) or the plugin's
  copies (`docs/packaging.md`). A skill body loads on invoke; a `context: fork` skill runs under the agent its
  `agent:` names (`triage`, `review-runner`, `auto-runner`) and returns a brief, never acts. The other four agents run under no skill: `review-runner` starts `review-lens` by name, `pr-review`'s main session starts `delta-runner` by name, and the swarm's
  orchestrator starts `verifier` and `builder` by name (`docs/swarm.md`).
- **Engine**: every script under `context-db/bin/` (reference: `docs/engine-cli.md`) reads the environment through
  `kit_profile.py` and the env store through `kb.py`; `session.py` / `gen_sessions.py` keep the registry,
  `mission.py` builds the mission-control page's data from it and the rest of the store, `gen_index.py` / `verify.py`
  the catalog, `kit_verify.py` / `review_gate.py` / `review_evidence.py` the kit's own checks.
- **Context DB**: `.context/` beside the kit (or `CLAUDE_PROJECT_DIR/.context` on a plugin install, `CONTEXT_ROOT`
  to override). Its spec is `.context/README.md` (seeded from `context-db/context-README.template.md`); the env
  store's is `docs/env-facts.md`.
- **Hooks and sync**: on a clone, `settings.json` runs `session-env` at `SessionStart` (`BATON` and `CLAUDE_PROJECT_DIR`
  for every Bash command, as on a plugin install) and `sync.sh` at `SessionEnd` (a fetch that holds a new release
  tag with a preview until `make claude_sync` fast-forwards `.claude/` to it, never a commit), and `hooks/pre-push` and `hooks/commit-msg` are git hooks installed by `setup.sh` /
  `sync.sh` (`core.hooksPath`). On a plugin install `hooks/hooks.json` runs at `SessionStart`: `session-env`
  re-exports plugin `userConfig` identity as `WORKSPACE_*`, plus `CLAUDE_PROJECT_DIR` and `BATON`, and
  `workspace-rules` injects `WORKSPACE.md`. On both paths the ctx-store adapter (`context-db/bin/ctx_adapter.py`) runs
  at `PreToolUse`, `PostToolUse` and `SessionStart`, a silent no-op until ctx-store is installed and a store is named
  (`docs/troubleshooting.md` § ctx-store hooks); its swarm STOP deny and the outbound lint (§ Outbound lint below)
  run at `PreToolUse` without ctx. A plugin install's second `SessionStart` command, `link-repo-skills`, links the skills
  of the repositories `skills.link_repos` names into the workspace's `.claude/skills` (none by default;
  `docs/plugin-setup.md` § Skills of your own repositories). After every context write the `PostToolUse` pass also commits and
  pushes a `.context/` that is its own git repository, and `SessionStart` pulls it (`context-db/bin/ctx_sync.py`,
  `docs/context-sync.md`).
- **Writes to the context DB go through ctx**: on an adopted store (`ctx_adapter.py adopt`, run once by `setup.sh`)
  the model writes a `.context/` doc with the ctx MCP server's tools (`ctx_str_replace`, `ctx_insert`, `ctx_log`,
  `ctx_fm`, `ctx_create`, `ctx_new`, `ctx_move`) — validated, locked and audited by ctx — and the `PreToolUse` hook
  denies a direct `Write`/`Edit` of one. The index's skip dirs (`sessions/`, `state/`, `memory/`, …) stay directly
  writable: `session.py` and the scripts own them. After every write the hooks touch the session's registry row and
  regenerate `INDEX.md` and `SESSION_INDEX.md`, so no skill runs `make index` as bookkeeping. The server is the
  plugin's `mcpServers` entry, or on a clone the workspace root's `.mcp.json` (`setup.sh` adds it,
  `settings.json` approves it); both start `ctx_adapter.py mcp`, which runs the pinned `ctx mcp` on the content root. A plugin install has no `sync.sh`: the kit moves with
  `claude plugin update` (`docs/sync.md`).

## Outbound lint

Every text that leaves the workspace goes through one lint, `context-db/bin/outbound_lint.py`; its docstring holds
the shape lists. It runs in two places:

- **Before a post leaves**: the `PreToolUse` hook (`ctx_adapter.py hook pre-tool-use`) lets a post candidate past
  its fast path: a `gh pr|issue` create, comment, edit, review, merge, close or reopen, a `gh api` write (`-f`/`-F`,
  `--input`, `-X`, `graphql`), `gh release create|edit`, a `git commit`, a GitHub or Slack MCP tool whose name says
  it writes. Any other call, a `gh api` read and an MCP read included, still exits there, before any import.
  `extract()` reads the command whole: line continuations joined, a value that starts with `-` or is attached
  (`-mTEXT`), a body on stdin (`-F -`, `--body-file -`, `--input -` from a heredoc, `<<<`, `< file` or a piped `cat`,
  `echo` or `printf`), a body file a heredoc in the same command writes, a `$(cat <<'EOF' … EOF)` body with quotes in
  it, `--trailer`, the wrappers `timeout`, `env`, `nice`, `sudo`, `xargs`, `command`, `bash -c` and `eval`, and the
  `gh api` fields whose key ends in `body`, `title` or `message` plus a `graphql` query. `check_post()` judges it:
  - **deny**, through the hook's deny output, naming the rule and never the token: a secret shape, an AI attribution
    line (in a post, a commit message or a commit trailer), and a chat send that is not a draft unless the env store's
    `outbound.chat_send` is `allow` (default `deny`; any other value or an unreadable store keeps the deny and says so).
    A shape quoted inside a code fence is still a hit: the text leaves with it.
  - **warn**, as `additionalContext` the model reads, the call goes through: a local path, a bare tracker key on a
    tracker that is not GitHub, a missing `session `<name>`` footer on a new PR, a chat format hit. A commit message is
    checked for the deny rules only.
  - **not checked** (a warning, never clean and never a deny): a call the candidate test matched whose text the hook
    cannot read — a command whose quotes do not parse, a value holding `$VAR`, `$(…)` or a backtick (its typed text is
    still linted), a body from another program's output, a missing or unreadable body file, a file an earlier part
    of the same command writes (the copy on disk is stale), `gh pr create --fill`, an MCP file content or canvas,
    and a post form the parser does not place on a command word (`ssh host gh pr comment …`, `find -exec git commit`,
    an unquoted backtick). Only a call that is positively no post passes silently: a read (`gh pr view`, `gh api -X
    GET`, `git log --grep commit`), a post form that types no text (`git commit --no-edit`), a mention (`echo gh pr
    comment …`, `grep "git commit"`).
  - **not read at all**: a post the candidate test does not see — a script file, a shell function or alias, a command
    name in a variable (`"$GH" pr comment`); a mail send; a `gh` call other than the forms above.
  - **fail open**: an error anywhere in the lint lets the call through and writes one line to the scratch dir's
    `hooks.log`; so does a text it could not read.
  - **size**: every check is linear in the text, so the hook stays inside its 10 s limit. Past `LINT_MAX` (262,144
    characters) only the secret and attribution checks run, on all of the text, and one `skipped` result names the
    rules that did not (it blocks on `review` and `reply`, it is a warning in the hook). Shell words past `SHELL_MAX`
    (262,144 characters, summed over the scripts a command holds) are split by a linear reader that gives shlex's
    words, so the verdict is the same; such a command is read up to `POSTS_MAX` (64) posts and `WORDS_MAX` (131,072)
    words, and denied past either.
    Past `BODY_MAX` (8 MiB) nothing is read, so the hook denies the call and names the size. The reasons are beside
    the constants in `outbound_lint.py`.
- **After the session**: `session_retro.py` finds the posts with the same parser (`outbound_lint.scan`, `_opts`,
  `_gh`) and reports them as candidates; it reads `gh pr|issue|api` and `git commit` as it did before, and it also
  looks for `gh` past the command word, a finder that may over-find.
