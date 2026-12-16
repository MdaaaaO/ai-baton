# Environment variables — every one the kit reads

One reference table per group, built from a scan of every tracked `.py`, `.sh`, `Makefile`/`*.mk` and
`hooks.json` file for `os.environ.get`/`os.getenv` and the shell `${NAME:-…}`/`${NAME:?…}`/`${NAME:+…}`
family — never hand-maintained (`context-db/tests/test_env_vars.py` runs the same scan and fails the
build the day a script reads a name that is not a row here). **Scope** is one of:

- **user-facing** — a knob a person sets to change behaviour (a timeout, a flag, an identity value).
- **internal** — plumbing between two of the kit's own processes, or an install-path override most
  machines never touch.
- **test-only** — read only by the eval/CI harness, never by a person.

A platform variable (`HOME`, `TMPDIR`, `CI`, `GITHUB_*`, `RUNNER_*`, `CLAUDE_*` from Claude Code,
`NO_COLOR`) carries no row: it is not the kit's to document. `WORKSPACE_*` identity variables are
listed below for completeness, but their single source of truth is `docs/packaging.md` § Identity and
`context-db/bin/kit_profile.py`'s `IDENTITY_KEYS`.

## Sync, session registry, evals

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `SYNC_FETCH_TIMEOUT` | `60` (seconds) | `sync.sh` | how long the SessionEnd hook's `git fetch` may run before `sync.sh` gives up | user-facing |
| `SYNC_LOCK_WAIT` | `30` (seconds) | `sync.sh` | how long one `sync.sh` waits for another's `flock` before giving up | user-facing |
| `SESSION_INDEX_MAX_ENDED` | `5` | `context-db/bin/gen_sessions.py` (exported by `context-db/Makefile` from `make … MAX_ENDED=<n>`) | how many ended sessions still show as rows in `SESSION_INDEX.md` | user-facing |
| `SESSION_ARCHIVE_DAYS` | `7` | `context-db/bin/gen_sessions.py` | how many days an ended session stays in the live index before it moves to `archive/` (a session whose named successor has registered, and one with no next-session prompt after `SESSION_ARCHIVE_NOPROMPT_HOURS`, move earlier; the starter's `sessions/<name>.md` path then resolves under `sessions/archive/`) | user-facing |
| `SESSION_ARCHIVE_NOPROMPT_HOURS` | `48` | `context-db/bin/gen_sessions.py` | how many hours after ending a session archives without a confirmation prompt | user-facing |
| `ACTIVE_SIZE_WARN` | `30000` (bytes, ctx-store's `SIZE_GUARD`) | `context-db/bin/verify.py` | size past which `make verify` warns about a doc of any type but `reference`/`repo` outside `archive/` and not `status: archived`; a store that sets `maintain.size_guard` sets this to the same value | user-facing |
| `REFERENCE_SIZE_WARN` | `65536` (bytes) | `context-db/bin/verify.py` | the same warning for a `type: reference` or `type: repo` doc, which is read in slices and may be larger | user-facing |
| `INDEX_SIZE_WARN` | `10240` (bytes) | `context-db/bin/verify.py` | size of `INDEX.md`'s `status: active` and `status: closed` rows past which `make verify` warns | user-facing |
| `INDEX_TOTAL_SIZE_WARN` | twice `INDEX_SIZE_WARN` (bytes) | `context-db/bin/verify.py` | size of the whole `INDEX.md` past which `make verify` warns, with the bytes per status | user-facing |
| `INDEX_REFERENCE_FOLD` | `12` (rows) | `context-db/bin/gen_index.py` (and `verify.py`, through it) | how many `status: reference` rows one domain may list in `INDEX.md` before they fold into one line | user-facing |
| `SESSION_STATS_PRICES` | the engine's built-in per-model table | `context-db/bin/session_stats.py` | one price row as `in,cw,cr,out[,cw_1h]`, for Opus, Fable, Mythos and any model the built-in table does not price | user-facing |
| `SESSION_STATS_SPLIT_THRESHOLD` | `150000` (tokens) | `context-db/bin/session_stats.py` | avg context over the window at/above which the split hint fires | user-facing |
| `SESSION_STATS_SPLIT_WINDOW` | `20` (turns) | `context-db/bin/session_stats.py` | how many of the most recent turns the split hint averages before firing | user-facing |
| `CTX_LINT_OFFLINE` | unset | `context-db/bin/ctx_lint.py` | `1` makes `ctx_lint.py check` skip `gh` entirely: every tracker claim is reported `UNCHECKED`, the mechanical checks still run | user-facing |
| `CTX_LINT_GH` | `gh` | `context-db/bin/ctx_lint.py` | the `gh` executable `ctx_lint.py check` calls for the batched tracker-state query; the tests point it at a stand-in | test-only |
| `EVAL_MIN_CASES` | `10` | `context-db/bin/eval_check.py` | minimum eval-suite case count before `eval_check.py` stops warning | test-only |
| `EVAL_MIN_EACH` | `3` | `context-db/bin/eval_check.py` | minimum near-miss count per eval case before `eval_check.py` stops warning | test-only |

## Scratch space and paths

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `CONTEXT_ROOT` | walk-up discovery (`docs/layout.md` § Content root) | `context-db/bin/kit_profile.py` (every script that asks `context_root()`), `skills/kit-health/kit-health.py` | override where the `.context/` document DB lives | user-facing |
| `KIT_SCRATCH` | computed per-session scratch dir | `context-db/bin/kit_profile.py` (`scratch()`) | override the per-session scratch directory outright | user-facing |
| `XDG_RUNTIME_DIR` | unset (falls back to `TMPDIR`/`/tmp`) | `context-db/bin/kit_profile.py` (`scratch()`) | the standard XDG per-user runtime dir; used as the scratch root's parent when set | internal |
| `XDG_CACHE_HOME` | `~/.cache` | `context-db/bin/kit_profile.py` (`scratch(stable=True)`), `context-db/bin/ctx_adapter.py` (the pinned ctx-store install) | the standard XDG cache dir; parent of the stable (per-user, cross-session) scratch dir and of the pinned ctx-store copy | internal |
| `BATON_ENV_FILE` | unset (the SessionStart hook's session-env block exports it on a plugin install) | `skills/kit-health/kit-health.py` | the path of the session env file, for a command the harness does not hand `CLAUDE_ENV_FILE` to; kit-health reads the file's `BATON` / `CLAUDE_PROJECT_DIR` lines through it | internal |
| `PROJECTS` | the computed workspace root (clone: kit's parent; plugin: `CLAUDE_PROJECT_DIR` or `$PWD`) | `setup.sh` | override the workspace root `setup.sh` installs into | user-facing |

## ctx-store adapter (`context-db/bin/ctx_adapter.py`)

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `KIT_CTX` | unset (the pinned install under `${XDG_CACHE_HOME:-~/.cache}/ai-baton-kit/ctx-store/<version>/`) | `context-db/bin/ctx_adapter.py` | a `ctx` executable to use instead of the pinned install; set but not an executable file means "not installed", never a fallback | user-facing |
| `CTX_STORE` | unset (the hooks name the content root with `--store`) | `context-db/bin/ctx_adapter.py` | ctx-store's own store locator; when set, the hooks leave it to ctx instead of naming the content root | user-facing |
| `CTX_ACTOR` | unset (the adapter defaults it to the registered session name for ctx; `ctx_sync.py` falls back to it after that name, before `WORKSPACE_USER`) | `context-db/bin/ctx_sync.py` | ctx-store's actor name; the context-sync pass reuses it as the commit author of the store when the repository has no `user.name` of its own | user-facing |
| `KIT_NO_CTX_FETCH` | unset | `setup.sh` | `1` skips `ctx_adapter.py install`'s network fetch of the pinned ctx-store release (its wheel, from PyPI, checked against the pinned sha256) and only prints the manual install/adopt commands, as setup.sh always did before; set by the setup tests so none of them downloads from the network | user-facing |

## `context-db/bin/new.sh` (`make new …`)

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `TYPE` | none (required) | `context-db/bin/new.sh` | the context-doc type to scaffold (`epic`, `reference`, `repo`, …) | user-facing |
| `SLUG` | none (required) | `context-db/bin/new.sh` | the new doc's kebab-case file slug | user-facing |
| `DOMAIN` | per-type default (e.g. `meetings`), else empty | `context-db/bin/new.sh` | the `.context/` domain folder the doc is placed under | user-facing |
| `TITLE` | `SLUG` | `context-db/bin/new.sh` | the doc's frontmatter title | user-facing |
| `KEY` | empty | `context-db/bin/new.sh` | an epic's tracker key, written to its `key:` frontmatter (the field `ctx resolve` matches first); `make new` takes it from the command line only | user-facing |

## `memory-prune`

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `MEMORY_DIR` | unset (the store's `memory/`, else the harness `~/.claude/projects/<slug>/memory`) | `skills/memory-prune/memory_check.py` | the auto-memory dir to audit; `--dir` wins over it | user-facing |
| `MEMORY_INDEX_WARN` | `12288` (bytes) | `skills/memory-prune/memory_check.py` | `MEMORY.md` size past which the check exits 1 and kit-health warns | user-facing |
| `MEMORY_LINE_WARN` | `150` (chars) | `skills/memory-prune/memory_check.py` | index line length past which the check exits 1 and kit-health warns | user-facing |

## `sign-queue`

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `SIGN_QUEUE_BY` | none — required (or pass `--by`) | `skills/sign-queue/enqueue.sh` | who a queued commit job is attributed to; neither this nor `--by` set exits 2 with a usage message | user-facing |
| `SIGN_QUEUE_SKIP_STYLE` | `0` | `skills/sign-queue/enqueue.sh` | `1` skips the commit-style check for one deliberate one-off enqueue | user-facing |
| `SIGN_QUEUE_JOB_TIMEOUT` | `300` (seconds) | `skills/sign-queue/signq.py` | how long `run_job` lets one job's `git`/`gh` chain run before killing the job and the processes it started | user-facing |
| `SIGN_QUEUE_ROOT` | unset | `skills/sign-queue/signq.py` | override the workspace root the queue resolves everything else from (a plugin install's own workaround) | internal |
| `SIGN_QUEUE_CONTEXT` | `SIGN_QUEUE_ROOT/.context`, else `kit_profile.context_root()` | `skills/sign-queue/enqueue.sh`, `skills/sign-queue/signq.py` | override which `.context/` the queue lives under | internal |
| `SIGN_QUEUE_DIR` | `<context>/state/sign-queue` | `skills/sign-queue/enqueue.sh`, `skills/sign-queue/signq.py` | override the queue directory itself | internal |

## `cost-report`

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `COST_REPORT_RETRY_DELAY` | `10` (seconds) | `skills/cost-report/cost_report.py` | first wait before retrying a rate-limited `gh search` call, doubled on each further retry (tests set it near 0) | test-only |

## `pr-review`

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `PR_REVIEW_HOME` | `<context>/state/pr-review` | `skills/pr-review/scripts/fetch-context.sh`, `post.sh`, `reply-threads.sh`, `submit-review.sh`, `trivial-check.py`, `skills/pr-scan/pr-scan.sh`, `skills/kit-health/kit-health.py` | override pr-review's state directory (a plugin install's script location is Claude Code's cache, wiped on update) | internal |
| `PR_REVIEW_AUTO` | `0` | `skills/pr-review/scripts/submit-review.sh` | `1` takes the trivial-PR auto-approve path (still refused unless `auto_approve.mode == "live"`; exit 2 for an inline comment, a body over 3 lines or 300 characters, or attribution wording; exit 8 for a bundle whose coverage record is missing, `files_complete` is not true or `coverage.unreadable` is non-empty) | internal |
| `PR_REVIEW_AUTO_COMMENT` | `0` | `skills/pr-review/scripts/submit-review.sh` | `1` takes the unattended auto-COMMENT path for direct review requests (exit 2 for a body over 300 characters beside inline comments, "Not checked" next to a CI phrase, or "Checked and fine"; still refused unless the event is `COMMENT`, `auto_comment.mode == "live"`, and the PR is not the user's own, or `PR_REVIEW_ALLOW_OWN=1` with a `COMMENT`) | internal |
| `PR_REVIEW_ALLOW_CLOSED` | `0` | `skills/pr-review/scripts/submit-review.sh` | `1` allows posting a review on a merged/closed PR (never APPROVE/REQUEST_CHANGES there) | internal |
| `PR_REVIEW_ALLOW_OWN` | `0` | `skills/pr-review/scripts/submit-review.sh` | `1` lets `--auto-comment` post a COMMENT on the user's own PR, only when the user asked for reviews of their own PRs (a lane that watches every PR of an epic); never APPROVE/REQUEST_CHANGES there | internal |
| `PR_REVIEW_FETCH_CONCURRENCY` | `6` | `skills/pr-review/scripts/fetch-context.sh` | how many blob fetches `fetch-context.sh` runs at once | user-facing |
| `bundle_blob_max_kb` (`config.json` key, not an env var) | `256` | `skills/pr-review/scripts/fetch-context.sh` | the largest single file, in KB, the review bundle stores; a bigger one is left out of `head/` and `base/` and listed in `skipped.tsv` as `size: <bytes>` (its diff stays in `diffs/`); `bundle_max_kb` caps by changed lines, this by bytes | user-facing |
| `voice_file` (`config.json` key, not an env var) | unset | `skills/pr-review/scripts/fetch-context.sh` | a path from the workspace root (no leading `/`, no `..`; keep it outside any repo checkout, or inside the context store: a path inside another git work tree or under `.worktrees/` is refused); its first 30 lines, at most 8192 bytes (cut at a whole line, one `errors.txt` line when cut), go to `$CTX/voice.md`, which `agents/review-runner.md` step 6 reads before any `comment`; unset: no file; unreadable: one line in `errors.txt`, exit 0 | user-facing |
| `max_sentence_words` (`config.json` key, not an env var) | unset | `skills/pr-review/scripts/submit-review.sh` | a whole number, 1 or more; `preview` prints one `warning: voice: ...` line on stderr when a sentence of the body or an inline comment is longer (code skipped); never refuses, no exit code changes | user-facing |
| `bundle_skip_globs` (`config.json` key, not an env var) | lockfiles, `*.min.*`, `*.snap`, snapshots, generated files (see `pr-review/config.example.json`) | `skills/pr-review/scripts/fetch-context.sh` | shell globs (matched against the whole path and the file's base name, so `go.sum` also skips `svc/go.sum`) of files never stored in the bundle; listed in `skipped.tsv` as `glob: …`; a set value replaces the default list | user-facing |
| `PR_REVIEW_FETCH_RETRY_DELAY` | `2` (seconds) | `skills/pr-review/scripts/fetch-context.sh` | base backoff before retrying a rate-limited blob fetch (tests set it near 0) | test-only |
| `PR_SCAN_OUT` | `kit_profile.py scratch --stable pr-scan` | `skills/pr-scan/pr-scan.sh` | override pr-scan's output directory (shared across sweeps by default) | internal |
| `LEDGER_APPEND_TIMEOUT` | `10` (seconds) | `skills/pr-review/scripts/ledger-append.sh` | how long to poll for the ledger lock before giving up (exit 3) — tests set it low to exercise the timeout quickly | test-only |

## `pr-watch`

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `PR_WATCH_BOT_LOGIN` | the repo's review bot from the env store (`github.review_bots`, else `github.review_bot`; `trivial-check.py` still reads only `github.review_bot` until that reader moves to the resolver) | `skills/pr-watch/pr-watch.sh`, `bot-verdict.sh`, `pr-merge.sh`, `skills/pr-review/scripts/trivial-check.py` | override the review bot's login for this run | user-facing |
| `PR_WATCH_SELF` | the resolved GitHub identity (`gh api user`, else `WORKSPACE_GITHUB_LOGIN`) | `skills/pr-watch/pr-watch.sh`, `skills/pr-watch/reply.sh` | override this session's own GitHub login | user-facing |
| `PR_WATCH_SYNC` | `1` | `skills/pr-watch/pr-watch.sh` | `0` disables keeping a waiting PR's branch synced with its base | user-facing |
| `PR_WATCH_SYNC_COOLDOWN` | `3600` (seconds) | `skills/pr-watch/pr-watch.sh` | how often a fast-moving base may re-trigger CI on the PR | user-facing |
| `PR_WATCH_KNOWN_RED` | empty | `skills/pr-watch/pr-watch.sh` | extended regex over the failure annotations of a PR's failing check runs, to mute a CHECK NOT GREEN as already-known-red (a mute that suppressed one expires on the next green) | user-facing |
| `PR_WATCH_REPLAY` | `0` | `skills/pr-watch/pr-watch.sh` | `1` re-emits the current bot verdict / CHECK NOT GREEN on start even when already reported, and clears the record of a used or expired `PR_WATCH_KNOWN_RED` mute | user-facing |
| `PR_WATCH_WORKTREE` | empty | `skills/pr-watch/pr-watch.sh` | path to this session's local checkout; a head move is tracked silently (not `HEAD MOVED`) when its committer is the configured login AND the sha is already a git object there — unset it and every push reads as a real move | user-facing |
| `PR_WATCH_RETRY_DELAY` | `2` (seconds) | `skills/pr-watch/pr-watch.sh` | delay between the 3 attempts a `gh` read gets before it is reported as `LOOKUP FAILED` (tests set it near 0) | user-facing |
| `PR_WATCH_BACKOFF_MAX` | `86400` (seconds) | `skills/pr-watch/pr-watch.sh` | cap on the interval between two repeats of the same alarm (an unresolved `CHECK NOT GREEN` on an unchanged head, a `LOOKUP FAILED` that lasts) | user-facing |
| `PR_WATCH_NOW` | empty | `skills/pr-watch/pr-watch.sh` | overrides "now" for the backoff clock and the auto-sync cooldown timer | test-only |

## Identity (`WORKSPACE_*`)

One reader, `context-db/bin/kit_profile.py`'s `identity()` (plugin option first, then the variable
itself — settings.local.json env or a shell export); full spec `docs/packaging.md` § Identity.

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `WORKSPACE_USER` | empty | `kit_profile.identity()` (cost-report, self-assessment ledger, kit-health) | the user's display name | user-facing |
| `WORKSPACE_GITHUB_LOGIN` | empty | `kit_profile.identity()` (pr-watch, cost-report, kit-health; `kit_profile.py review-facts` for pr-review/pr-scan) | the user's GitHub login | user-facing |
| `WORKSPACE_TZ` | `tz_default` from the env store, else UTC | `kit_profile.identity()` / `kit_profile.tz()` (session registry, session-stats, self-assessment) | the IANA zone timestamps render in | user-facing |
| `WORKSPACE_SLACK_SELF_DM` | empty | `kit_profile.identity()` (slack-draft) | the user's own chat DM channel id, where drafts park | user-facing |
| `WORKSPACE_SLACK_LATTICE_DM` | empty | `kit_profile.identity()` (self-assessment, kit-health) | the performance-review bot's DM channel id | user-facing |

## CI-only

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `PR_TITLE` | empty | `.github/scripts/check-pr-issue.sh` | the PR title, passed in by the pr-issue CI check | internal |
| `PR_BODY` | empty | `.github/scripts/check-pr-issue.sh` | the PR body, passed in by the pr-issue CI check | internal |
| `PR_AUTHOR` | empty | `.github/scripts/check-pr-issue.sh` | the PR author's login, passed in by the pr-issue CI check | internal |
| `GH_TOKEN` | unset (falls back to the local `gh` login) | `.github/scripts/check-pr-issue.sh`, `.github/scripts/ci-retry.sh`, `.github/scripts/main-guard.sh`, `skills/kit-health/kit-health.py` | the token `gh` calls authenticate with; also how kit-health tells a sandbox proxy-token machine from a normal login | internal |
| `REPO` | empty | `.github/scripts/ci-retry.sh`, `.github/scripts/main-guard.sh` | the repo in `<owner>/<repo>` form, passed in by the ci-retry and main-guard workflow steps | internal |
| `SHA` | empty | `.github/scripts/main-guard.sh` | the pushed commit's full sha, passed in by the main-guard workflow step | internal |
| `ACTOR` | empty | `.github/scripts/main-guard.sh` | the login that pushed, passed in by the main-guard workflow step | internal |
| `FORCED` | `false` | `.github/scripts/main-guard.sh` | whether the push was forced, passed in by the main-guard workflow step | internal |
| `MAIN_GUARD_ATTEMPTS` | `6` | `.github/scripts/main-guard.sh` | how many times the commit-to-PR lookup retries before an empty result is flagged as a direct push | internal |
| `MAIN_GUARD_PAUSE_SECONDS` | `10` (seconds) | `.github/scripts/main-guard.sh` | how long main-guard.sh waits between retries | internal |
| `RUN_ID` | empty | `.github/scripts/ci-retry.sh` | the `ci` run to judge, passed in by the ci-retry workflow step | internal |
| `RUN_ATTEMPT` | the run's latest attempt | `.github/scripts/ci-retry.sh` | the attempt that finished, passed in by the ci-retry workflow step | internal |
| `CI_RETRY_MAX_ATTEMPTS` | `4` | `.github/scripts/ci-retry.sh` | how many attempts a `ci` run gets in all; the attempt that reaches it is not re-run | internal |
| `CI_RETRY_DRY` | unset | `.github/scripts/ci-retry.sh` | when set, ci-retry.sh decides and says so but never re-runs (asks about a real run safely) | internal |
| `HEARTBEAT_DETACHED` | unset | `skills/session-register/heartbeat.sh` | internal flag the script sets on its own detached re-exec, so the child knows not to fork again | internal |

## Third-party version pins — `.github/versions.env`

Not read through `os.environ`/`${NAME:-…}` in a script; a workflow step sources the file
(`. .github/versions.env`) and then uses the bare name (`$CLAUDE_CODE_VERSION`). One pin per tool,
bumped only there (`docs/contributing.md` § Releases); checked by
`context-db/tests/test_ci_hygiene.py`'s `VersionsSinglePlace` and the parity test below.

| Name | Default | Read by | Purpose | Scope |
|---|---|---|---|---|
| `CLAUDE_CODE_VERSION` | `2.1.283` | `ci.yml`, `evals.yml`, `tree-review.yml` | the Claude Code CLI version those workflows install | internal |
| `CONVENTIONAL_RELEASE_VERSION` | `0.3.1` | `release.yml`, `pr-title.yml`, `workspace.mk` (`kit_release`) | the exact `conventional-release` pin (never a floating range) | internal |
| `PYYAML_VERSION` | `6.0.3` | `ci.yml` (every job running `make … test`) | a real YAML parser to cross-check frontmatter against, alongside the kit's own lenient one | internal |
