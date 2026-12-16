# Troubleshooting — silent hooks, kit-health RED findings, uninstalling, a dropped CI job

Every kit hook is written to never fail loudly: a broken hook must not break the session. That means a real
failure produces no error dialog and no non-zero exit — only a line in the transcript, or nothing at all. This
page says where to look, and how to remove the kit once you no longer want it.

## 1. A hook failed and printed nothing (or you're not sure)

### SessionStart (`hooks/hooks.json`)

Runs three things every session: `kit_profile.py session-env` (exports the plugin identity into
`$CLAUDE_ENV_FILE`), `kit_profile.py workspace-rules` (prints `WORKSPACE.md` into the session on a plugin
install) and `kit_profile.py link-repo-skills` (§ Skills of your repositories, below). The hook always `exit 0`s — Claude Code itself never sees it as failed — so the only signal is what it
prints and where its stderr went:

- **A failing call** leaves one line in `<scratch>/hooks.log`, as every command of `hooks/hooks.json` and of `settings.json` does (§ The
  hooks log below); `link-repo-skills` also keeps its notes there when it passes. Find the scratch directory the
  same way any skill does:

  ```sh
  python3 $BATON/context-db/bin/kit_profile.py scratch   # prints the directory; hooks.log lives inside it
  ```

- **`session-env` failing** prints one line into the session itself: `ai-baton: session-env failed writing to
  $CLAUDE_ENV_FILE - see <path>/hooks.log`, or `- (no log available)` when the scratch directory could not be
  used. Look there first.
- **`workspace-rules` failing** prints `ai-baton: the SessionStart hook could not load WORKSPACE.md
  (kit_profile.py workspace-rules failed) - the always-on rules are missing from this session; run /kit-health`.
  Do that — § 4 of a kit-health run checks the exact wiring this hook depends on (below).
- **`link-repo-skills` removing links** is no failure. It prints `ai-baton: removed <n> skill link(s) into <repos>: a
  cloned repo's skills are now linked into .claude/skills only when the user names the repo in skills.link_repos`,
  then the command that names them (with many repositories the line points to `/kit-health`, which prints both). The
  next start has nothing to remove and says nothing (§ Skills of your repositories, below).

Nothing prints at all only when the first two commands succeed and the third had no link to remove — a session with no
`ai-baton:` line at start had a clean SessionStart hook.

### Skills of your repositories (`link-repo-skills`, plugin install)

Claude Code loads a repository's own `.claude/skills/` only after a session touches a file in that repository.
`link-repo-skills` makes them visible from the start to a session at the workspace root: it links
`<workspace>/<repo>/.claude/skills/<skill>/` as `<workspace>/.claude/skills/<skill>` (depth 1 only), **for the
repositories you name in `skills.link_repos` and for no other** ([how to name one](plugin-setup.md#skills-of-your-own-repositories)).

**What changed.** From v0.13.0 to v0.18.0 the step linked the skills of every repository in the workspace. A linked skill
has the trust of the workspace root, and cloning a repository is not a decision to trust it. So a cloned repository's
skills now load at the root only after you name the repository.

At each session start the step

- removes the links into a repository that is not named (one you made by hand too), and those whose `SKILL.md` is gone.
  It never touches a real skill folder, or a link that points anywhere else;
- never links a skill folder that holds a `.claude-plugin` directory, in a named repository either, because Claude Code
  loads such a folder as a plugin and not as a skill. It removes a link whose folder gained one;
- skips a skill whose name is taken in `<workspace>/.claude/skills/`.

A skill it did not link, and a malformed `skills.link_repos` (which it ignores), is one `repo skills: …` line in
`hooks.log`. `/kit-health` § 4 lists what is linked, what is not and why; only a link that should not be there is an
error. The step does nothing on a clone install, where `.claude/` is the kit checkout itself.

### The hooks log (both installs)

Every command in `hooks/hooks.json` (plugin) and in the root `settings.json` (clone) runs through `hooks/log-fail.sh`. A command that exits non-zero leaves one
line in `<scratch>/hooks.log`: `<UTC time> hook <command> exit <code>: <error line>`, the error line cut to 200
characters (the first stderr line, or the last when the first opens a Python traceback). The line never holds the
hook's input, but an error line can name a path the input gave, such as the transcript path; the log stays in your
own scratch directory. The log is written only when it is a regular file or absent (a symlink or a FIFO is refused),
and it takes no more lines once it reaches 1 MiB. A hook that Claude Code kills at its `timeout` leaves no line. A clone install needs `.claude/hooks/log-fail.sh`, which
ships with the checkout.

### SessionEnd (`settings.json`, clone only)

A plugin install has no SessionEnd hook (`docs/sync.md`'s banner). On a clone, the SessionEnd hook runs
`sync.sh` in the background through `hooks/log-fail.sh`, with both streams thrown away and its own exit code ignored
(`… >/dev/null 2>&1 || true`) — by design, since an async hook's output is not visible anywhere a person would
see it. The caller still sees nothing, but a non-zero exit leaves one line in `hooks.log` (§ The hooks log): exit 3,
when another sync holds the lock, reads `hook sh <path to sync.sh> exit 3: sync.sh: skipped, lock busy — …`. `sync.sh` does not rely on that output surfacing: it writes `.sync-status` (`ok <sha>` / `error <reason>`
/ `offline …` / `pending …`) and appends to `sync.log` on every run, and `sync-check.sh` reads `.sync-status` at
the next `session-register` so a refused pull is never silent for long. `docs/sync.md` § What `sync.sh` does has
the full state table; to see a failure immediately rather than at the next registration, run
`sh $BATON/sync.sh` yourself from the workspace root.

### ctx-store hooks (`PreToolUse` deny, `PostToolUse`, `SessionStart` briefs — both install paths)

`hooks/hooks.json` (plugin) and `settings.json` (clone) also run the ctx-store adapter,
`context-db/bin/ctx_adapter.py` (`docs/engine-cli.md`), which calls ctx-store's `ctx` through its verbs only:

| Event | Call |
|---|---|
| `PreToolUse` on `Write`/`Edit`/`MultiEdit`/`NotebookEdit` of a `*.md` doc under an adopted content root | deny, with a reason that names the ctx tool to use; exempt: the index's skip dirs (`bin _templates sessions handoff memory state`), dot dirs, `INDEX.md`/`SESSION_INDEX.md` and what the store settings ignore (`README.md` at any level). Not adopted, ctx missing, or any adapter error: no decision |
| `PreToolUse` on a `Bash` post candidate (`gh pr`/`gh issue` create, comment, edit, review, merge, close, reopen; a `gh api` write; `gh release create`/`edit`; `git commit`) or a GitHub/Slack MCP write | outbound lint (`outbound_lint.py`), no ctx needed: deny a secret shape, an AI attribution line or a chat send (`outbound.chat_send` is `deny` unless `allow`); a local path, a bare tracker key, a missing footer or a text it could not read ("not checked") only warns; a lint that raises lets the call through and writes one line to `hooks.log` |
| `PostToolUse` on `Write`/`Edit`/`MultiEdit`/`NotebookEdit` of a file under the content root | `ctx validate --changed --adopt`, synchronous; findings come back as the hook's `systemMessage` (a `ctx validate: …` line); any other failure except `NO_STORE`, a timeout included, comes back as `ctx validate did not run: <first error line>`, so validation never stops unnoticed |
| the same, `async`, and a write through a ctx MCP tool | `ctx touch --session <session_id>`: the heartbeat of the registry row `session register` stamped with the harness session id; then `INDEX.md` and `SESSION_INDEX.md` are regenerated (`gen_index.py`, `gen_sessions.py --no-archive` — with or without ctx; a failure is logged to `hooks.log` in the scratch dir) |
| `SessionStart` `startup`/`resume`/`clear` | `ctx brief --registry`, byte-budgeted, into the session's context |
| `SessionStart` `compact` | `ctx brief --session <session_id>`, byte-budgeted |

Each is a silent no-op (exit 0, no output) when ctx is not installed or no store is named or found, so a machine
that has not adopted ctx-store sees nothing. The adapter names the store with `CTX_STORE` when set, else
`--store <content root>`. To check it: `python3 $BATON/context-db/bin/ctx_adapter.py where` (exit 1 says what is
missing), `… install` fetches the pinned release, `KIT_CTX` points at another `ctx` (`docs/env-vars.md`). Changes made
through `Bash` are not seen by the hook; the next hooked write's `validate --changed` picks them up.

**`… install` fails with `CERTIFICATE_VERIFY_FAILED`** — the fetch from PyPI uses Python's own trust store, not git's,
and this Python has no CA bundle. On a python.org build for macOS run its `Install Certificates.command`; elsewhere
point `SSL_CERT_FILE` at the system bundle (e.g. `/etc/ssl/certs/ca-certificates.crt`) and run `install` again.

**"`<doc>` is a doc in the adopted ctx store … may not write it"** — the `PreToolUse` deny. Nothing is broken: write
the doc through the ctx MCP tools the reason names (`ctx_str_replace` for an `Edit`, `ctx_create` or `ctx_new` for
a `Write`, `ctx_log` for a Session-log line, `ctx_fm` for a frontmatter field), keyed by the path without `.md`.
When the session has no ctx tools (`/mcp` does not list `ctx` — restart after a plugin update, or on a clone
re-run `setup.sh`, which adds the server to the workspace `.mcp.json`), the same verbs run from Bash:
`python3 $BATON/context-db/bin/ctx_adapter.py ctx str_replace <key> --old "…" --new "…"` (`ctx help <verb>`). A
ctx tool answering `NO_STORE` means the store is not adopted: `python3 $BATON/context-db/bin/ctx_adapter.py adopt`
(once; it writes the kit's store settings where there are none and never overwrites; `/kit-health` § 5 reports it).

### Stop (`hooks/hooks.json` and `settings.json` — both install paths)

When a turn ends, `context-db/bin/carousel_check.py hook` reads the end of the final reply. A reply that ends on a
prose ask in a turn with no `AskUserQuestion` call is blocked once: the model gets one `carousel check: …` line and
answers again in the same turn, so you see one extra turn. The rule, the once-guard and what stays silent:
`docs/carousel.md` § Two leaks that are breaches too. An input the check cannot judge blocks nothing; it leaves one line in `hooks.log` (§ The hooks log). To see what it makes of a reply, save the
reply's text and run `python3 $BATON/context-db/bin/carousel_check.py check <file>`: it prints the ask kind, or nothing.

## 2. Start here: `/kit-health`

Whenever something about the kit seems off — a skill misbehaves, a session looks like it's missing rules, a hook
printed a line you don't understand — `/kit-health` is the first command, not a last resort. It is read-only
(only `--stamp` writes), checks the kit itself, this machine's env store, and the wiring the hooks above depend
on, and exits `0` GREEN, `1` AMBER, `2` RED. `skills/kit-health/SKILL.md` has the full walk; this page only
covers what a RED finding means and how to fix it.

## 3. The five most common RED findings

A RED finding is an `ERR`-level check; kit-health prints the section (`kit`, `config`, `machine`, `engine`, …)
with each one. These five cover most first-run and after-a-move problems:

| Finding (as kit-health prints it, trimmed) | Section | Fix |
|---|---|---|
| `env store missing` | config | `python3 $BATON/context-db/bin/kb.py init --blank`, then fill `config.json` (`kb.py config-set`) and facts (`kb.py set`) — or just re-run `sh $BATON/setup.sh`, which does the same and seeds everything else too |
| `no identity from any source: settings.local.json missing … and no WORKSPACE_* in the environment` | machine | `sh $BATON/setup.sh` seeds `settings.local.json` from the example (edit it), or `/plugin configure ai-baton` on a plugin install |
| `root CLAUDE.md missing` | machine | `sh $BATON/setup.sh` seeds it from `CLAUDE.example.md` — only when the file is absent, so this fires after a manual delete or a workspace root moved without it |
| `CLAUDE.md imports @.claude/WORKSPACE.md but the file is missing` (clone), or `CLAUDE.md does not import @.claude/WORKSPACE.md` | machine | add the line `@.claude/WORKSPACE.md` right after the preamble on a clone; on a plugin install this import should not exist at all — the plugin's SessionStart hook injects it (kit-health tells you which case you're in) |
| `kit-verify failed: …` | kit | the message quotes `kit_verify.py`'s own output — almost always a frontmatter or body rule on a skill/agent you just edited; `make -C $BATON/context-db verify-skill UNIT=skills/<name>` re-runs the same check on just that unit |

Every other RED and every AMBER is specific enough to act on directly from what kit-health prints; the walk in
`skills/kit-health/SKILL.md` § 4 (Fix / Ticket / Accept) covers how to resolve one once you understand it.

## 4. Uninstalling

`setup.sh` has no `--uninstall` flag: what it creates is either a file it seeds only when absent (safe to leave —
nothing re-creates or depends on it once the kit is gone) or a symlink/config value with one clear owner. The
manual list below removes exactly what `setup.sh` creates, nothing that holds your own content, and separately by
install mode (`docs/packaging.md` § Install mode names the three).

Two artifacts are common to both modes:

- **The harness memory symlink** — `~/.claude/projects/<workspace root with every / turned into ->/memory`,
  pointing at `.context/memory`. Remove the symlink (`rm <that path>`); your notes stay in `.context/memory`
  untouched, since the symlink is only the harness's side of the link.
- **`.context/`** (the env store, the context DB, memory, self-assessment, kit-health stamps) is your captured knowledge,
  not kit wiring — keep it unless you mean to discard that too. Delete it only as a deliberate last step, after
  the two mode-specific sections below.

**Clone** (`.claude/` is a git checkout of the kit):

1. `rm -rf .claude` — removes the checkout itself, `settings.local.json`, `.context/state/pr-review/config.json`'s
   seed source, and the kit's own git hooks config (`core.hooksPath`), since all of it lives inside that directory.
2. In the root `CLAUDE.md`, delete the lines `@.claude/WORKSPACE.md` and `@.context/reference/environment.md`
   (or delete the whole file if the kit created it and you never added your own preamble).
3. In the root `Makefile`, delete the line `include .claude/workspace.mk` — delete the file entirely when that
   was its only line.
4. Remove the harness memory symlink (above).
5. `rm -rf "${XDG_CACHE_HOME:-$HOME/.cache}/ai-baton-kit/ctx-store"` if you ran `ctx_adapter.py install` (the pinned
   ctx-store copy lives outside the checkout).

**Plugin** (`claude plugin install ai-baton@ai-baton-kit`):

1. `claude plugin uninstall ai-baton@ai-baton-kit` removes it from Claude Code's plugin cache.
2. `claude plugin marketplace remove ai-baton-kit`, if you added no other plugin from that marketplace.
3. Remove `<workspace root>/.claude/settings.local.json` (a plugin install keeps identity beside the workspace,
   never in the plugin cache) — delete `<workspace root>/.claude/` entirely if the kit was the only thing that
   used it. Else delete the links into your repositories' skills there, which no session start removes any more:
   `find <workspace root>/.claude/skills -maxdepth 1 -type l` lists the candidates.
4. In the root `CLAUDE.md`, delete the line `@.context/reference/environment.md` (a plugin install's `CLAUDE.md`
   never imports `@.claude/WORKSPACE.md` — that came from the SessionStart hook at runtime, so there is no line
   on disk for it to leave behind).
5. Remove the harness memory symlink (above).
6. `rm -rf "${XDG_CACHE_HOME:-$HOME/.cache}/ai-baton-kit/ctx-store"` if you ran `ctx_adapter.py install` (the pinned
   ctx-store copy lives outside the plugin cache).

Either way, `/kit-health` won't run again once step 1 is done — there is nothing left to check.

## 5. A macOS check is cancelled with no steps

A `macos n/3` check of `ci` that ends `cancelled` with no steps and the annotation "The job was not acquired by Runner
of type hosted even after multiple attempts" never got a machine: GitHub drops a job its hosted pool cannot serve in
about 15 minutes, whatever the job's `timeout-minutes` says. Nothing to fix in the change. `ci-retry.yml` re-runs the
failed jobs of such a run on its own, and the next attempt takes the other macOS pool (`docs/contributing.md`
§ Where CI runs); its notice in the `ci-retry` run says what it decided. It stops after the fourth attempt, and it
leaves a run alone when any other job failed, when a newer push or a person cancelled the run, or when the pull
request's head moved on. Re-run by hand (*Re-run failed jobs*) only when another job really failed and its fix is in, or when the
last automatic attempt was dropped too. A run a newer push superseded, or one whose pull request moved on, needs
nothing: the newer run is the one that counts, and re-running the old one would cancel it.
